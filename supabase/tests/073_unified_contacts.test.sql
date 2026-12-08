-- Unified Contacts, Reversible Contact Archive (A5), Revisit Timers, Upline Privacy (Gaps A-F),
-- Downline Monthly Sales Totals, Customer Conversions, and Team + Personal Monthly Goals.
-- Self-contained (workspaces 'ucw' & 'ucz'), brand-neutral, completely rolled back.
begin;
create extension if not exists pgtap with schema extensions;
select plan(630);

-- ---------------------------------------------------------------------------
-- Helpers (in pg_temp)
-- ---------------------------------------------------------------------------
create function pg_temp.login(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-00000007300' || p_n)::uuid $$;
create function pg_temp.conn(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-00000007310' || p_n)::uuid $$;
create function pg_temp.hash(p_text text) returns text language sql immutable as $$
  select encode(sha256(convert_to(p_text, 'utf8')), 'hex') $$;

create function pg_temp.as_postgres() returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', '', true);
  perform set_config('app.agent_connection_id', '', true);
end $$;

create function pg_temp.as_login(p_n int) returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', json_build_object(
    'sub', pg_temp.login(p_n), 'role', 'authenticated', 'aud', 'authenticated')::text, true);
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

create function pg_temp.pretend_connector_session() returns void language plpgsql as $$
begin
  execute $f$
    create or replace function agent_private.via_connector() returns boolean
    language sql stable set search_path = '' as $b$ select true $b$;
  $f$;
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

create function pg_temp.try(p_sql text) returns text language plpgsql as $$
declare
  v_rows int;
begin
  begin
    execute p_sql;
    get diagnostics v_rows = row_count;
    raise exception 'rows=%', v_rows using errcode = 'XX999';
  exception
    when sqlstate 'XX999' then return sqlerrm;
    when others then return sqlstate;
  end;
end $$;

create function pg_temp.try_as(p_n int, p_sql text) returns text language plpgsql as $$
begin
  perform pg_temp.as_login(p_n);
  return pg_temp.try(p_sql);
end $$;

create function pg_temp.run_as(p_n int, p_sql text) returns text language plpgsql as $$
declare
  v_rows int;
begin
  perform pg_temp.as_login(p_n);
  begin
    execute p_sql;
    get diagnostics v_rows = row_count;
    return 'rows=' || v_rows;
  exception when others then return sqlstate;
  end;
end $$;

create function pg_temp.ids_from(p_doc jsonb, p_arr text, p_path text[]) returns text language sql immutable as $$
  select coalesce((select string_agg(e #>> p_path, ',' order by e #>> p_path)
                     from jsonb_array_elements(coalesce(p_doc -> p_arr, '[]'::jsonb)) e), '')
$$;

-- ---------------------------------------------------------------------------
-- Fixtures: workspace 'ucw' (non-UTC timezone) & 'ucz'
-- Logins: 1 Lena (leader, ibo), 2 Alex (apprentice under Lena), 3 Bea (ibo under Alex),
--         4 Dee (apprentice, Lena's deputy), 5 Xavier (crossline ibo), 6 Cal (candidate prospect)
-- ---------------------------------------------------------------------------
insert into public.workspaces (id, name, timezone) values
  ('ucw', 'Unified Contacts Team',
   case when extract(hour from now() at time zone 'UTC') >= 10 then 'Pacific/Kiritimati' else 'Pacific/Pago_Pago' end),
  ('ucz', 'Other Team', 'America/Chicago');

create temp table uct as select app_private.workspace_today('ucw') as today;
grant select on uct to public;

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date, list_tier, rating, how_known) values
  ('ucl',     'ucw', 'Lena Leader',     'ibo',        null,  null,  (select today - 900 from uct), null, null,   null),
  ('uca',     'ucw', 'Alex Apprentice', 'apprentice', 'ucl', null,  (select today - 120 from uct), null, null,   null),
  ('ucb',     'ucw', 'Bea Ibo',         'ibo',        'uca', null,  (select today - 400 from uct), null, null,   null),
  ('ucd',     'ucw', 'Dee Deputy',      'apprentice', 'ucl', null,  (select today - 90  from uct), null, null,   null),
  ('ucx',     'ucw', 'Xavier Outsider', 'ibo',        null,  null,  (select today - 600 from uct), null, null,   null),
  ('ucc',     'ucw', 'Cal Candidate',   'prospect',   'ucl', 'ucl', null,                          null, null,   null),
  ('uc_c1',   'ucw', 'Case Contact',    'contact',    'uca', 'uca', null,                          'A',  'hot',  'Neighbor'),
  ('uc_p1',   'ucw', 'Pat Prospect',    'prospect',   'uca', 'uca', null,                          'B',  'warm', 'Gym'),
  ('uc_k1',   'ucw', 'Cora Customer',   'customer',   'uca', 'uca', null,                          'C',  'cold', 'Coffee shop'),
  ('uc_dual', 'ucw', 'Devon Dual',      'customer',   'uca', 'uca', null,                          'A',  'hot',  'Coworker'),
  ('uc_co',   'ucw', 'Orla Cals',       'prospect',   'ucc', 'ucc', null,                          null, null,   null),
  ('ucz1',    'ucz', 'Zed Elsewhere',   'ibo',        null,  null,  (select today - 500 from uct), null, null,   null);

insert into auth.users (instance_id, id, aud, role, email)
select '00000000-0000-0000-0000-000000000000', pg_temp.login(n), 'authenticated', 'authenticated', 'uc-test-' || n || '@uc.test'
  from generate_series(1, 6) n;

insert into public.members (workspace_id, person_id, user_id, role) values
  ('ucw', 'ucl', pg_temp.login(1), 'leader'),
  ('ucw', 'uca', pg_temp.login(2), 'member'),
  ('ucw', 'ucb', pg_temp.login(3), 'member'),
  ('ucw', 'ucd', pg_temp.login(4), 'member'),
  ('ucw', 'ucx', pg_temp.login(5), 'member'),
  ('ucw', 'ucc', pg_temp.login(6), 'member');

insert into public.deputies (workspace_id, leader_id, deputy_id) values ('ucw', 'ucl', 'ucd');
insert into public.feature_switches (workspace_id, feature, enabled) values ('ucw', 'agents', true);

insert into public.agent_connections (id, user_id, person_id, workspace_id, label, key_hash, access, downline_write_until) values
  (pg_temp.conn(1), pg_temp.login(1), 'ucl', 'ucw', 'Lena write',   pg_temp.hash('uc-k1'), 'write', now() + interval '4 hours'),
  (pg_temp.conn(2), pg_temp.login(2), 'uca', 'ucw', 'Alex write',   pg_temp.hash('uc-k2'), 'write', null),
  (pg_temp.conn(3), pg_temp.login(3), 'ucb', 'ucw', 'Bea write',    pg_temp.hash('uc-k3'), 'write', null),
  (pg_temp.conn(5), pg_temp.login(5), 'ucx', 'ucw', 'Xavier write', pg_temp.hash('uc-k5'), 'write', null);

insert into public.event_categories (id, workspace_id, name, icon, tone, allows_virtual, uses_tickets, uses_travel, counts_for_missed_followups, welcomes_customers, position)
values ('uc-cat', 'ucw', 'Product night', 'calendar', 'neutral', true, false, false, true, true, 99);

insert into public.events (id, workspace_id, name, date, category_id, created_by)
values ('uc_ev1', 'ucw', 'Product Showcase', (select today - 2 from uct), 'uc-cat', 'ucl');

-- ===========================================================================
-- SECTION 1: Unified Contacts schema, constraints, dual-board, promotion/undo,
--            and recursive visible_person_ids()
-- ===========================================================================
select hasnt_table('public', 'list_entries', 'retired list_entries table is gone');
select hasnt_column('public', 'people', 'referred_by_entry', 'retired people.referred_by_entry column is gone');

select has_column('public', 'people', col, 'public.people has column ' || col)
  from unnest(array['list_tier', 'rating', 'how_known', 'added_by', 'archived_at', 'archived_by']) col;

select ok(exists(select 1 from pg_constraint where conrelid = 'public.people'::regclass and conname = con),
          'public.people has constraint ' || con)
  from unnest(array['people_team_no_owner', 'people_archived_contact_only', 'people_archived_pair']) con;

select ok(exists(select 1 from pg_indexes where schemaname = 'public' and tablename = 'people' and indexname = idx),
          'public.people has archive index ' || idx)
  from unnest(array['people_archived_by_idx', 'people_archived_idx']) idx;

-- Valid list_tier and rating values succeed
select is(pg_temp.try_as(2, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, list_tier, rating, how_known)
  values ('uc-val-1', 'ucw', 'Valid Tier', 'contact', 'uca', 'B', 'warm', 'Met at park')$$),
  'rows=1', 'valid list_tier and rating insert succeeds');
select is(pg_temp.try_as(2, $$update public.people set list_tier = null, rating = null where id = 'uc_c1'$$),
  'rows=1', 'clearing list_tier and rating to null succeeds');

-- Invalid list_tier / rating / biz_class rejected with 23514
select is(pg_temp.try_as(2, $$update public.people set list_tier = 'D' where id = 'uc_c1'$$), '23514', 'invalid list_tier D rejected');
select is(pg_temp.try_as(2, $$update public.people set list_tier = 'a' where id = 'uc_c1'$$), '23514', 'lowercase list_tier a rejected');
select is(pg_temp.try_as(2, $$update public.people set rating = 'lukewarm' where id = 'uc_c1'$$), '23514', 'invalid rating lukewarm rejected');
select is(pg_temp.try_as(2, $$update public.people set rating = 'HOT' where id = 'uc_c1'$$), '23514', 'uppercase rating HOT rejected');
select pg_temp.as_postgres();
select is(pg_temp.try($$insert into public.people (id, workspace_id, name, biz_class, owner_id)
  values ('uc-bad-cls', 'ucw', 'Bad Class', 'lead', 'uca')$$), '23514', 'invalid biz_class lead rejected by check constraint');

-- Symmetric owner_id / sponsor_id + added_by stamping
select is(pg_temp.run_as(2, $$insert into public.people (id, workspace_id, name, biz_class, owner_id)
  values ('uc-sym-1', 'ucw', 'Sym One', 'contact', 'uca')$$), 'rows=1', 'Alex adds contact with owner_id only');
select is(pg_temp.q($$select owner_id || ':' || sponsor_id || ':' || added_by from public.people where id = 'uc-sym-1'$$),
  'uca:uca:uca', 'owner_id, sponsor_id, and added_by are stamped symmetrically');

select is(pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, sponsor_id)
  values ('uc-sym-2', 'ucw', 'Sym Two', 'prospect', 'uca')$$), 'rows=1', 'Lena adds prospect for Alex with sponsor_id only');
select is(pg_temp.q($$select owner_id || ':' || sponsor_id || ':' || added_by from public.people where id = 'uc-sym-2'$$),
  'uca:uca:ucl', 'sponsor_id mirrors to owner_id and added_by records actor');

-- Team member owner_id is normalized to null
select is(pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id)
  values ('uc-tm-1', 'ucw', 'Team Norm', 'apprentice', 'ucl', 'ucl')$$), 'rows=1', 'Lena adds apprentice even if owner_id passed');
select is(pg_temp.q($$select coalesce(owner_id, 'NULL') || ':' || sponsor_id from public.people where id = 'uc-tm-1'$$),
  'NULL:ucl', 'people_guard clears owner_id to null on team members');

-- Dual-board on ONE people row (uc_dual): cards, tasks, notes coexist on both boards
select is(pg_temp.run_as(2, $$select public.move_pipeline_card('uc_dual', 'first_meeting', 'uc-mv-d1')$$),
  'rows=1', 'uc_dual moves on recruiting board');
select is(pg_temp.run_as(2, $$select public.move_customer_card('uc_dual', 'first_sale', 'uc-mv-d2')$$),
  'rows=1', 'uc_dual moves on customer board simultaneously');
select is(pg_temp.q($$select (select count(*) from public.people where name = 'Devon Dual')::text || ':'
  || (select column_id from public.pipeline_cards where person_id = 'uc_dual') || ':'
  || (select column_id from public.customer_cards where entry_id = 'uc_dual')$$),
  '1:first_meeting:first_sale', 'single people row holds both recruiting and customer cards with zero duplicates');

select is(pg_temp.run_as(2, $$
  insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id) values ('uc-tr-dual', 'ucw', 'uc_dual', 'Recruiting follow-up', 'uca');
  insert into public.card_tasks (id, workspace_id, entry_id, title, assignee_id) values ('uc-tc-dual', 'ucw', 'uc_dual', 'Customer follow-up', 'uca');
  insert into public.card_notes (id, workspace_id, person_id, body) values ('uc-nr-dual', 'ucw', 'uc_dual', 'Recruiting note');
  insert into public.card_notes (id, workspace_id, entry_id, body) values ('uc-nc-dual', 'ucw', 'uc_dual', 'Customer note');
$$), 'rows=1', 'tasks and notes coexist on both boards for the same person id');

-- Promotion to apprentice + undo returning to Contacts + direct team departure
select is(pg_temp.run_as(2, $$select public.move_pipeline_card('uc_p1', 'registered', 'uc-mv-reg')$$),
  'rows=1', 'Alex promotes uc_p1 to registered');
select is(pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') || ':' || sponsor_id || ':' || coalesce(pipeline_stage, 'NULL') || ':' || (business_start_date = (select today from uct))::text from public.people where id = 'uc_p1'$$),
  'apprentice:NULL:uca:apprentice:true', 'promotion sets apprentice, owner_id=null, sponsor_id=uca, business_start_date=today');

select is(pg_temp.run_as(2, $$delete from public.pipeline_moves where id = 'uc-mv-reg'$$),
  'rows=1', 'Alex undoes registration move');
select is(pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') || ':' || sponsor_id || ':' || coalesce(business_start_date::text, 'NULL') from public.people where id = 'uc_p1'$$),
  'prospect:uca:uca:NULL', 'undoing registration returns row to Contacts with symmetric owner_id=sponsor_id');

select is(pg_temp.run_as(1, $$update public.people set biz_class = 'contact' where id = 'uc-tm-1'$$),
  'rows=1', 'Lena returns team member uc-tm-1 directly to Contacts');
select is(pg_temp.q($$select owner_id || ':' || sponsor_id || ':' || coalesce(pipeline_stage, 'NULL') from public.people where id = 'uc-tm-1'$$),
  'ucl:ucl:NULL', 'leaving team sets owner_id=sponsor_id and clears pipeline_stage');

-- Recursive visible_person_ids(): uplines & deputy see candidate-sponsored uc_co; candidate sees only self
select pg_temp.as_login(1);
select is((select count(*)::int from public.people where id = 'uc_co'), 1, 'Lena sees candidate-sponsored contact uc_co');
select pg_temp.as_login(4);
select is((select count(*)::int from public.people where id = 'uc_co'), 1, 'Deputy Dee sees candidate-sponsored contact uc_co');
select pg_temp.as_login(6);
select is((select string_agg(id, ',' order by id) from public.people), 'ucc', 'Candidate Cal sees only himself (not uc_co)');

-- ===========================================================================
-- SECTION 2: Revisit behavior on BOTH move_pipeline_card & move_customer_card
--            + Gap F undo restoration
-- ===========================================================================
-- Recruiting board: all 3 revisit outcomes preserve revisit_at & trimmed revisit_note
select is(pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_c1', 'not_now', 'uc-rp-1', p_revisit_at => %L::date, p_revisit_note => '  Check after Q2  ')$$, (select today + 30 from uct))),
  'rows=1', 'recruiting: move to not_now with revisit');
select is(pg_temp.q($$select column_id || ':' || revisit_at::text || ':' || revisit_note from public.pipeline_cards where person_id = 'uc_c1'$$),
  'not_now:' || (select (today + 30)::text from uct) || ':Check after Q2', 'recruiting not_now stores revisit_at and trimmed revisit_note');

select is(pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_c1', 'referral_source', 'uc-rp-2', p_revisit_at => %L::date, p_revisit_note => 'Ask for intros')$$, (select today + 60 from uct))),
  'rows=1', 'recruiting: move to referral_source with revisit');
select is(pg_temp.q($$select column_id || ':' || revisit_at::text || ':' || revisit_note from public.pipeline_cards where person_id = 'uc_c1'$$),
  'referral_source:' || (select (today + 60)::text from uct) || ':Ask for intros', 'recruiting referral_source preserves revisit');

select is(pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_c1', 'not_interested', 'uc-rp-3', p_revisit_at => %L::date, p_revisit_note => 'Try next year')$$, (select today + 180 from uct))),
  'rows=1', 'recruiting: move to not_interested with revisit');
select is(pg_temp.q($$select column_id || ':' || revisit_at::text || ':' || revisit_note from public.pipeline_cards where person_id = 'uc_c1'$$),
  'not_interested:' || (select (today + 180)::text from uct) || ':Try next year', 'recruiting not_interested preserves revisit');

-- Recruiting same-column updates on not_interested
select is(pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_c1', 'not_interested', 'uc-rp-4', p_revisit_at => %L::date, p_revisit_note => 'Try next year')$$, (select today + 200 from uct))),
  'rows=1', 'recruiting: same-column update changing only revisit_at succeeds');
select is(pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_c1', 'not_interested', 'uc-rp-5', p_revisit_at => %L::date, p_revisit_note => 'Updated note only')$$, (select today + 200 from uct))),
  'rows=1', 'recruiting: same-column update changing only revisit_note succeeds');
select is(pg_temp.try_as(2, format($$select public.move_pipeline_card('uc_c1', 'not_interested', p_revisit_at => %L::date, p_revisit_note => '  Updated note only  ')$$, (select today + 200 from uct))),
  '22023', 'recruiting: same-column move with unchanged date and trimmed note raises 22023');

-- Recruiting Gap F: move from not_interested to active clears revisit, undo restores prior revisit!
select is(pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_c1', 'first_meeting', 'uc-rp-6', p_revisit_at => %L::date, p_revisit_note => 'Should clear')$$, (select today + 10 from uct))),
  'rows=1', 'recruiting: move to active column succeeds');
select is(pg_temp.q($$select coalesce(revisit_at::text, 'NULL') || ':' || coalesce(revisit_note, 'NULL') from public.pipeline_cards where person_id = 'uc_c1'$$),
  'NULL:NULL', 'recruiting: active column always clears revisit_at and revisit_note');
select is(pg_temp.run_as(2, $$delete from public.pipeline_moves where id = 'uc-rp-6'$$),
  'rows=1', 'recruiting: undo move from not_interested to active');
select is(pg_temp.q($$select column_id || ':' || coalesce(revisit_at::text, 'NULL') || ':' || coalesce(revisit_note, 'NULL') from public.pipeline_cards where person_id = 'uc_c1'$$),
  'not_interested:' || (select (today + 200)::text from uct) || ':Updated note only', 'recruiting Gap F: undo restores prior revisit_at and revisit_note');

-- Recruiting do_not_contact always clears & refuses same-column revisit
select is(pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_c1', 'do_not_contact', 'uc-rp-7', p_revisit_at => %L::date, p_revisit_note => 'Should clear')$$, (select today + 30 from uct))),
  'rows=1', 'recruiting: move to do_not_contact');
select is(pg_temp.q($$select coalesce(revisit_at::text, 'NULL') || ':' || coalesce(revisit_note, 'NULL') from public.pipeline_cards where person_id = 'uc_c1'$$),
  'NULL:NULL', 'recruiting: do_not_contact always clears revisit_at and revisit_note');
select is(pg_temp.try_as(2, format($$select public.move_pipeline_card('uc_c1', 'do_not_contact', p_revisit_at => %L::date)$$, (select today + 45 from uct))),
  '22023', 'recruiting: same-column move on do_not_contact raises 22023');

-- Recruiting revisit_note length check (501 rejected, 500 accepted) & clearing revisit_at to null in-place
select is(pg_temp.try_as(2, $$select public.move_pipeline_card('uc_c1', 'not_now', p_revisit_note => repeat('x', 501))$$),
  '23514', 'recruiting: revisit_note > 500 chars rejected with 23514');
select is(pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_c1', 'not_now', 'uc-rp-8', p_revisit_at => %L::date, p_revisit_note => repeat('x', 500))$$, (select today + 15 from uct))),
  'rows=1', 'recruiting: revisit_note = 500 chars accepted');
select is(pg_temp.run_as(2, $$select public.move_pipeline_card('uc_c1', 'not_now', 'uc-rp-9', p_revisit_at => null, p_revisit_note => 'Never mind')$$),
  'rows=1', 'recruiting: same-column update clearing revisit_at to null succeeds');

-- Customer board: all 3 revisit outcomes, same-column updates, Gap F undo, do_not_contact, active clear, note length
select is(pg_temp.run_as(2, format($$select public.move_customer_card('uc_c1', 'not_now', 'uc-rc-1', p_revisit_at => %L::date, p_revisit_note => '  Summer promo  ')$$, (select today + 30 from uct))),
  'rows=1', 'customer: move to not_now with revisit');
select is(pg_temp.q($$select column_id || ':' || revisit_at::text || ':' || revisit_note from public.customer_cards where entry_id = 'uc_c1'$$),
  'not_now:' || (select (today + 30)::text from uct) || ':Summer promo', 'customer not_now stores revisit_at and trimmed revisit_note');

select is(pg_temp.run_as(2, format($$select public.move_customer_card('uc_c1', 'referral_source', 'uc-rc-2', p_revisit_at => %L::date, p_revisit_note => 'Send referrals')$$, (select today + 60 from uct))),
  'rows=1', 'customer: move to referral_source with revisit');
select is(pg_temp.run_as(2, format($$select public.move_customer_card('uc_c1', 'referral_source', 'uc-rc-3', p_revisit_at => %L::date, p_revisit_note => 'Send referrals')$$, (select today + 90 from uct))),
  'rows=1', 'customer: same-column update changing only revisit_at succeeds');
select is(pg_temp.run_as(2, format($$select public.move_customer_card('uc_c1', 'referral_source', 'uc-rc-4', p_revisit_at => %L::date, p_revisit_note => 'Ref note 2')$$, (select today + 90 from uct))),
  'rows=1', 'customer: same-column update changing only revisit_note succeeds');
select is(pg_temp.try_as(2, format($$select public.move_customer_card('uc_c1', 'referral_source', p_revisit_at => %L::date, p_revisit_note => ' Ref note 2 ')$$, (select today + 90 from uct))),
  '22023', 'customer: same-column move with unchanged date and trimmed note raises 22023');

select is(pg_temp.run_as(2, format($$select public.move_customer_card('uc_c1', 'not_interested', 'uc-rc-5', p_revisit_at => %L::date, p_revisit_note => 'Next year')$$, (select today + 180 from uct))),
  'rows=1', 'customer: move to not_interested with revisit');
select is(pg_temp.q($$select column_id || ':' || revisit_at::text || ':' || revisit_note from public.customer_cards where entry_id = 'uc_c1'$$),
  'not_interested:' || (select (today + 180)::text from uct) || ':Next year', 'customer not_interested preserves revisit');

-- Customer Gap F: move to active clears, undo restores prior revisit!
select is(pg_temp.run_as(2, format($$select public.move_customer_card('uc_c1', 'contact', 'uc-rc-6', p_revisit_at => %L::date, p_revisit_note => 'Should clear')$$, (select today + 5 from uct))),
  'rows=1', 'customer: move to active column succeeds');
select is(pg_temp.q($$select coalesce(revisit_at::text, 'NULL') || ':' || coalesce(revisit_note, 'NULL') from public.customer_cards where entry_id = 'uc_c1'$$),
  'NULL:NULL', 'customer: active column always clears revisit_at and revisit_note');
select is(pg_temp.run_as(2, $$delete from public.customer_moves where id = 'uc-rc-6'$$),
  'rows=1', 'customer: undo move from not_interested to active');
select is(pg_temp.q($$select column_id || ':' || coalesce(revisit_at::text, 'NULL') || ':' || coalesce(revisit_note, 'NULL') from public.customer_cards where entry_id = 'uc_c1'$$),
  'not_interested:' || (select (today + 180)::text from uct) || ':Next year', 'customer Gap F: undo restores prior revisit_at and revisit_note');

-- Customer do_not_contact + length check
select is(pg_temp.run_as(2, format($$select public.move_customer_card('uc_c1', 'do_not_contact', 'uc-rc-7', p_revisit_at => %L::date, p_revisit_note => 'Should clear')$$, (select today + 30 from uct))),
  'rows=1', 'customer: move to do_not_contact');
select is(pg_temp.q($$select coalesce(revisit_at::text, 'NULL') || ':' || coalesce(revisit_note, 'NULL') from public.customer_cards where entry_id = 'uc_c1'$$),
  'NULL:NULL', 'customer: do_not_contact always clears revisit_at and revisit_note');
select is(pg_temp.try_as(2, format($$select public.move_customer_card('uc_c1', 'do_not_contact', p_revisit_at => %L::date)$$, (select today + 45 from uct))),
  '22023', 'customer: same-column move on do_not_contact raises 22023');
select is(pg_temp.try_as(2, $$select public.move_customer_card('uc_c1', 'not_now', p_revisit_note => repeat('x', 501))$$),
  '23514', 'customer: revisit_note > 500 chars rejected with 23514');
select is(pg_temp.run_as(2, $$select public.move_customer_card('uc_c1', 'not_now', 'uc-rc-8', p_revisit_note => repeat('x', 500))$$),
  'rows=1', 'customer: revisit_note = 500 chars accepted');

-- ===========================================================================
-- SECTION 3: Full upline_privacy RLS + Gaps A, B, C, D, E
-- ===========================================================================
-- Absent-row open defaults & null owner defaults
select pg_temp.as_login(1);
select is(public.upline_contacts_access('uca'), 'edit', 'absent upline_privacy defaults contacts_access to edit');
select is(public.upline_sales_access('uca'), 'detailed', 'absent upline_privacy defaults sales_access to detailed');
select is(public.upline_recruiting_access('uca'), 'edit', 'absent upline_privacy defaults recruiting_access to edit');
select is(public.upline_contacts_access(null) || ':' || public.upline_sales_access(null) || ':' || public.upline_recruiting_access(null),
  'private:totals_only:private', 'null owner defaults to private/totals_only/private');

-- Check constraints on upline_privacy
select is(pg_temp.try_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access) values ('uca', 'ucw', 'hidden')$$),
  '23514', 'invalid contacts_access rejected');
select is(pg_temp.try_as(2, $$insert into public.upline_privacy (person_id, workspace_id, sales_access) values ('uca', 'ucw', 'private')$$),
  '23514', 'invalid sales_access rejected');
select is(pg_temp.try_as(2, $$insert into public.upline_privacy (person_id, workspace_id, recruiting_access) values ('uca', 'ucw', 'readonly')$$),
  '23514', 'invalid recruiting_access rejected');

-- Owner-only write & visibility on upline_privacy
select is(pg_temp.try_as(1, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access) values ('uca', 'ucw', 'private')$$),
  '42501', 'upline Lena cannot insert upline_privacy for Alex');
select is(pg_temp.try_as(3, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access) values ('uca', 'ucw', 'private')$$),
  '42501', 'downline Bea cannot insert upline_privacy for Alex');
select is(pg_temp.try_as(6, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access) values ('ucc', 'ucw', 'private')$$),
  '42501', 'candidate Cal cannot insert own upline_privacy');

select is(pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, sales_access, recruiting_access)
  values ('uca', 'ucw', 'edit', 'detailed', 'edit')$$), 'rows=1', 'Alex inserts own upline_privacy row');
select pg_temp.as_login(1);
select is((select count(*)::int from public.upline_privacy where person_id = 'uca'), 1, 'upline Lena reads Alex''s upline_privacy');
select pg_temp.as_login(3);
select is((select count(*)::int from public.upline_privacy where person_id = 'uca'), 0, 'downline Bea cannot read Alex''s upline_privacy');
select pg_temp.as_login(5);
select is((select count(*)::int from public.upline_privacy where person_id = 'uca'), 0, 'crossline Xavier cannot read Alex''s upline_privacy');
select is(pg_temp.try_as(1, $$update public.upline_privacy set contacts_access = 'private' where person_id = 'uca'$$),
  'rows=0', 'upline Lena cannot update Alex''s upline_privacy');
select is(pg_temp.try_as(1, $$delete from public.upline_privacy where person_id = 'uca'$$),
  'rows=0', 'upline Lena cannot delete Alex''s upline_privacy');
select pg_temp.as_postgres();
select is(has_table_privilege('anon', 'public.upline_privacy', 'SELECT'), false, 'anon cannot select upline_privacy');

-- Setup baseline check-in, customer card, and recruiting card/tasks for Gap B/C/D tests under Alex
select pg_temp.as_login(2);
select public.move_customer_card('uc_k1', 'contact', 'uc-k1-c1');
insert into public.contacts (id, workspace_id, person_id, by_id, date, note, source)
  values ('uc-ci-k1', 'ucw', 'uc_k1', 'uca', (select today from uct), 'Initial check-in', 'manual');
insert into public.card_tasks (id, workspace_id, person_id, title, done, assignee_id)
  values ('uc-t-done', 'ucw', 'uc_dual', 'Already done task', true, 'uca');

-- Under contacts_access = 'edit': Lena edits uc_k1 & inserts missed_event_notes (Gap D baseline)
select is(pg_temp.try_as(1, $$update public.people set notes = 'Coach note' where id = 'uc_k1'$$),
  'rows=1', 'under contacts_access=edit Lena can edit uc_k1');
select is(pg_temp.try_as(1, $$insert into public.missed_event_notes (id, workspace_id, person_id, event_id, note)
  values ('uc-men-1', 'ucw', 'uc_k1', 'uc_ev1', 'Missed showcase')$$),
  'rows=1', 'Gap D baseline: under contacts_access=edit Lena can add missed_event_notes on uc_k1');

-- Under contacts_access = 'view', recruiting_access = 'view'
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is((select count(*)::int from public.people where id = 'uc_k1') + (select count(*)::int from public.customer_cards where entry_id = 'uc_k1'),
  2, 'under contacts_access=view Lena still reads uc_k1 and its customer card');
select is(pg_temp.try_as(1, $$update public.people set notes = 'Nope' where id = 'uc_k1'$$), 'rows=0', 'view-only: Lena cannot update uc_k1');
select is(pg_temp.try_as(1, $$delete from public.people where id = 'uc_k1'$$), 'rows=0', 'view-only: Lena cannot delete uc_k1');
select is(pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id) values ('uc-blk-c', 'ucw', 'Blocked', 'contact', 'uca')$$),
  '42501', 'view-only: Lena cannot insert contact for Alex');
select is(pg_temp.try_as(1, $$select public.move_customer_card('uc_k1', 'first_meeting')$$), '42501', 'view-only: Lena cannot move customer card');
select is(pg_temp.try_as(1, $$insert into public.card_tasks (id, workspace_id, entry_id, title) values ('uc-blk-t', 'ucw', 'uc_k1', 'Nope')$$),
  '42501', 'view-only: Lena cannot insert customer card_tasks');
select is(pg_temp.try_as(1, $$insert into public.card_notes (id, workspace_id, entry_id, body) values ('uc-blk-n', 'ucw', 'uc_k1', 'Nope')$$),
  '42501', 'view-only: Lena cannot insert customer card_notes');

-- Gap C: public.contacts check-in write refusal under view-only privacy (team check-ins still allowed!)
select pg_temp.as_login(1);
select is((select count(*)::int from public.contacts where id = 'uc-ci-k1'), 1, 'Gap C: Lena still reads check-in on view-only contact');
select is(pg_temp.try_as(1, $$insert into public.contacts (id, workspace_id, person_id, by_id, date, note) values ('uc-ci-blk', 'ucw', 'uc_k1', 'ucl', (select today from uct), 'Blocked')$$),
  '42501', 'Gap C: Lena cannot insert check-in on view-only contact');
select is(pg_temp.try_as(1, $$update public.contacts set note = 'Hacked' where id = 'uc-ci-k1'$$),
  'rows=0', 'Gap C: Lena cannot update check-in on view-only contact');
select is(pg_temp.try_as(1, $$delete from public.contacts where id = 'uc-ci-k1'$$),
  'rows=0', 'Gap C: Lena cannot delete check-in on view-only contact');
select is(pg_temp.try_as(1, $$insert into public.contacts (id, workspace_id, person_id, by_id, date, note) values ('uc-ci-tm', 'ucw', 'uca', 'ucl', (select today from uct), 'Team check-in ok')$$),
  'rows=1', 'Gap C: Lena can still log check-in on team member uca');

-- Gap D: is_customer_upline & missed_event_notes under view-only
select pg_temp.as_login(1);
select is(public.is_customer_upline('uc_k1'), false, 'Gap D: is_customer_upline is false for Lena under contacts_access=view');
select is(pg_temp.try_as(1, $$insert into public.missed_event_notes (id, workspace_id, person_id, event_id, note)
  values ('uc-men-blk', 'ucw', 'uc_k1', 'uc_ev1', 'Blocked')$$), '42501', 'Gap D: Lena cannot add missed_event_notes under contacts_access=view');
select is(pg_temp.try_as(2, $$insert into public.missed_event_notes (id, workspace_id, person_id, event_id, note)
  values ('uc-men-own', 'ucw', 'uc_k1', 'uc_ev1', 'Owner ok')$$), 'rows=1', 'Gap D: owner Alex can still add missed_event_notes');

-- Gap B: agent_complete_card_task refuses cleanly under view-only privacy (open & already-done tasks)
select pg_temp.as_postgres();
select pg_temp.pretend_connector_session();
select pg_temp.as_connector(1, 1);
select is(public.agent_complete_card_task('uc-tr-dual', true) ->> 'error',
  'You are not allowed to change that task. Nothing was changed.', 'Gap B: agent_complete_card_task refuses view-only recruiting task');
select is(pg_temp.q($$select done::text from public.card_tasks where id = 'uc-tr-dual'$$),
  'false', 'Gap B: recruiting task done stays false');
select ok(pg_temp.q($$select result from public.agent_audit where tool = 'complete_card_task' order by at desc, id desc limit 1$$) like 'refused:%',
  'Gap B: refusal is recorded in agent_audit');
select is(public.agent_complete_card_task('uc-tc-dual', true) ->> 'error',
  'You are not allowed to change that task. Nothing was changed.', 'Gap B: agent_complete_card_task refuses view-only customer task');
select is(pg_temp.q($$select done::text from public.card_tasks where id = 'uc-tc-dual'$$),
  'false', 'Gap B: customer task done stays false');
select is(public.agent_complete_card_task('uc-t-done', true) ->> 'error',
  'You are not allowed to change that task. Nothing was changed.', 'Gap B: already-done task also refuses under view-only instead of saying already done');

-- Recruiting view-only direct RLS checks (with contacts_access = 'private')
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'view' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is((select count(*)::int from public.people where id = 'uc_k1')
  + (select count(*)::int from public.customer_cards where entry_id = 'uc_k1')
  + (select count(*)::int from public.customer_moves where entry_id = 'uc_k1'),
  0, 'contacts_access=private hides pure customer uc_k1 from people, customer_cards, and customer_moves');
select is(public.is_customer_upline('uc_k1'), false, 'Gap D: is_customer_upline is false under contacts_access=private');
select is(pg_temp.try_as(1, $$insert into public.missed_event_notes (id, workspace_id, person_id, event_id, note)
  values ('uc-men-priv', 'ucw', 'uc_k1', 'uc_ev1', 'Blocked')$$), '42501', 'Gap D: missed_event_notes blocked under contacts_access=private');
select pg_temp.as_login(1);
select is((select count(*)::int from public.people where id = 'uc_p1')
  + (select count(*)::int from public.pipeline_cards where person_id = 'uc_dual')
  + (select count(*)::int from public.card_tasks where id = 'uc-tr-dual')
  + (select count(*)::int from public.card_notes where id = 'uc-nr-dual'),
  4, 'recruiting_access=view lets Lena read recruiting people, cards, tasks, and notes');
select is(pg_temp.try_as(1, $$select public.move_pipeline_card('uc_p1', 'contact')$$), '42501', 'recruiting view-only: Lena cannot move pipeline card');
select is(pg_temp.try_as(1, $$insert into public.card_tasks (id, workspace_id, person_id, title) values ('uc-blk-rt', 'ucw', 'uc_p1', 'Nope')$$),
  '42501', 'recruiting view-only: Lena cannot insert recruiting card_tasks');
select is(pg_temp.try_as(1, $$insert into public.card_notes (id, workspace_id, person_id, body) values ('uc-blk-rn', 'ucw', 'uc_p1', 'Nope')$$),
  '42501', 'recruiting view-only: Lena cannot insert recruiting card_notes');
select is(pg_temp.try_as(1, $$update public.pipeline_cards set note = 'Nope' where person_id = 'uc_dual'$$),
  'rows=0', 'recruiting view-only: Lena cannot update pipeline_cards');

-- Both private: pure recruiting prospect & pure customer completely hidden; owner still sees & edits
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is((select count(*)::int from public.people where id in ('uc_p1', 'uc_dual'))
  + (select count(*)::int from public.pipeline_cards where person_id = 'uc_dual')
  + (select count(*)::int from public.pipeline_moves where person_id = 'uc_dual'),
  0, 'contacts+recruiting private hides uc_p1 and uc_dual from people, pipeline_cards, pipeline_moves');
select is(pg_temp.try_as(2, $$update public.people set notes = 'Owner still edits' where id = 'uc_k1'$$),
  'rows=1', 'owner Alex still sees and edits own contacts when private');

-- Gap A1: Dual-board cross-track isolation (contacts_access='private', recruiting_access='edit')
-- Add a sale on uc_dual to verify sales SELECT RLS does not leak granular sales under contacts_access='private'
select pg_temp.as_postgres();
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv)
  values ('uc-s-dual', 'ucw', 'uc_dual', 'uca', 'Starter Pack', date '2026-10-05', 100, 30);
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is((select count(*)::int from public.sales where id = 'uc-s-dual'), 0,
  'Gap A1: sales SELECT RLS hides dual-board customer sale under contacts_access=private even when sales_access=detailed');
select pg_temp.as_connector(1, 1);
select is(position('uc_dual' in pg_temp.ids_from(public.agent_list_customers(p_mine_only => false), 'customers', array['id'])), 0,
  'Gap A1: agent_list_customers omits dual-board contact when contacts_access=private');
select is(public.agent_update_customer('uc_dual', '{"notes":"leak"}'::jsonb) ->> 'error',
  'No such customer among your customers. Nothing was changed.',
  'Gap A1: agent_update_customer gives no-such-customer refusal with zero existence leak');
select is(position('uc_dual' in pg_temp.ids_from(public.agent_list_cards('customer', p_mine_only => false), 'cards', array['person', 'id'])), 0,
  'Gap A1: agent_list_cards(customer) omits dual-board contact when contacts_access=private');
select is(public.agent_get_card('uc_dual', 'customer') ->> 'error',
  'No such card among the cards you can see on the customer board.',
  'Gap A1: agent_get_card(customer) refuses private customer track on dual-board contact');
select ok(position('uc_dual' in pg_temp.ids_from(public.agent_list_prospects(), 'prospects', array['id'])) > 0,
  'Gap A1: agent_list_prospects still shows dual-board contact because recruiting_access=edit');

-- Gap A2: Dual-board cross-track isolation (contacts_access='edit', recruiting_access='private')
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);
select pg_temp.as_connector(1, 1);
select is(position('uc_dual' in pg_temp.ids_from(public.agent_list_prospects(), 'prospects', array['id']))
  + position('uc_p1' in pg_temp.ids_from(public.agent_list_prospects(), 'prospects', array['id'])), 0,
  'Gap A2: agent_list_prospects omits uc_dual and uc_p1 when recruiting_access=private');
select is(position('uc_dual' in pg_temp.ids_from(public.agent_list_cards('recruiting', p_mine_only => false), 'cards', array['person', 'id']))
  + position('uc_p1' in pg_temp.ids_from(public.agent_list_cards('recruiting', p_mine_only => false), 'cards', array['person', 'id'])), 0,
  'Gap A2: agent_list_cards(recruiting) omits uc_dual and uc_p1 when recruiting_access=private');
select is(public.agent_get_card('uc_dual', 'recruiting') ->> 'error',
  'No such card among the cards you can see on the recruiting board.',
  'Gap A2: agent_get_card(recruiting) refuses private recruiting track on dual-board contact');
select is(public.agent_update_prospect('uc_dual', '{"notes":"leak"}'::jsonb) ->> 'error',
  'No such prospect among the people you can see. Nothing was changed.',
  'Gap A2: agent_update_prospect gives no-such-prospect refusal when recruiting_access=private');
select is(public.agent_move_pipeline_card('uc_dual', 'contact') ->> 'error',
  'No such contact among the people you can see. Nothing was moved.',
  'Gap A2: agent_move_pipeline_card gives no-such-contact refusal when recruiting_access=private');
select ok(position('uc_dual' in pg_temp.ids_from(public.agent_list_customers(p_mine_only => false), 'customers', array['id'])) > 0,
  'Gap A2: agent_list_customers still shows dual-board contact because contacts_access=edit');

-- Clean up temporary uc_dual sale before Section 4 exact monthly totals
select pg_temp.as_postgres();
delete from public.sales where id = 'uc-s-dual';

-- Gap E: BEFORE INSERT of prospect under contacts_access='view'/'private', recruiting_access='edit'
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc-ge-p1', 'ucw', 'GapE Prospect', 'prospect', 'uca', 'uca')$$), 'rows=1',
  'Gap E: upline can insert prospect when contacts_access=view and recruiting_access=edit');
select is(pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc-ge-c1', 'ucw', 'GapE Contact', 'contact', 'uca', 'uca')$$), '42501',
  'Gap E: upline still blocked from inserting contact when contacts_access=view');
select is(pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc-ge-k1', 'ucw', 'GapE Customer', 'customer', 'uca', 'uca')$$), '42501',
  'Gap E: upline still blocked from inserting customer when contacts_access=view');
select is(pg_temp.try_as(1, $$update public.people set biz_class = 'prospect' where id = 'uc_k1'$$), 'rows=0',
  'Gap E security: upline cannot hijack view-only customer by updating biz_class to prospect');

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc-ge-p2', 'ucw', 'GapE Prospect 2', 'prospect', 'uca', 'uca')$$), 'rows=1',
  'Gap E: upline can insert prospect when contacts_access=private and recruiting_access=edit');
select is(pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc-ge-c2', 'ucw', 'GapE Contact 2', 'contact', 'uca', 'uca')$$), '42501',
  'Gap E: upline still blocked from inserting contact when contacts_access=private');

-- ===========================================================================
-- SECTION 4: sales_access = 'totals_only' & downline_monthly_sales_totals()
-- ===========================================================================
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id = 'uca';
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-s1', 'ucw', 'uc_k1', 'uca', 'Vitamins',   date '2026-10-05', 300, 100),
  ('uc-s2', 'ucw', 'uc_k1', 'uca', 'Protein',    date '2026-10-20', 150, 50),
  ('uc-s3', 'ucw', 'uca',   'uca', 'Personal',   date '2026-10-25', 200, 75),
  ('uc-s4', 'ucw', 'uc_k1', 'uca', 'Energy',     date '2026-11-10', 120, 40),
  ('uc-sx', 'ucw', 'ucx',   'ucx', 'Crossline',  date '2026-10-10', 3000, 999);

select pg_temp.as_login(1);
select is((select count(*)::int from public.sales where person_id = 'uca'), 4,
  'under default sales_access=detailed Lena sees all 4 granular sales for Alex');

select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, sales_access, recruiting_access)
  values ('uca', 'ucw', 'edit', 'totals_only', 'edit')$$);

select pg_temp.as_login(1);
select is((select count(*)::int from public.sales where person_id = 'uca'), 0,
  'under sales_access=totals_only Lena sees 0 granular sales rows for Alex');
select is(pg_temp.try_as(1, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv)
  values ('uc-s-blk', 'ucw', 'uc_k1', 'Nope', date '2026-10-28', 10, 5)$$), '42501',
  'under totals_only Lena cannot insert sale for Alex''s customer');
select is(pg_temp.try_as(1, $$update public.sales set amount = 999 where id = 'uc-s1'$$), 'rows=0',
  'under totals_only Lena cannot update Alex''s sale');
select is(pg_temp.try_as(1, $$delete from public.sales where id = 'uc-s1'$$), 'rows=0',
  'under totals_only Lena cannot delete Alex''s sale');

select pg_temp.as_login(2);
select is((select count(*)::int from public.sales where person_id = 'uca'), 4,
  'owner Alex still sees all 4 of his own sales under totals_only');

select pg_temp.as_login(1);
select is((select total_pv::text || ':' || total_amount::text || ':' || sale_count::text
             from public.downline_monthly_sales_totals() where person_id = 'uca' and month = '2026-10'),
  '225.00:650.00:3', 'downline_monthly_sales_totals returns exact 2026-10 aggregate under totals_only');
select is((select total_pv::text || ':' || total_amount::text || ':' || sale_count::text
             from public.downline_monthly_sales_totals() where person_id = 'uca' and month = '2026-11'),
  '40.00:120.00:1', 'downline_monthly_sales_totals returns exact 2026-11 aggregate under totals_only');
select is((select count(*)::int from public.downline_monthly_sales_totals() where person_id = 'ucx'), 0,
  'downline_monthly_sales_totals excludes crossline ucx');

-- Even with contacts_access='private' AND sales_access='totals_only', totals stay exact
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is((select total_pv::text || ':' || total_amount::text || ':' || sale_count::text
             from public.downline_monthly_sales_totals() where person_id = 'uca' and month = '2026-10'),
  '225.00:650.00:3', 'downline_monthly_sales_totals stays exact when both contacts_access=private and sales_access=totals_only');

select pg_temp.as_login(5);
select is((select count(*)::int from public.downline_monthly_sales_totals() where person_id = 'uca'), 0,
  'crossline Xavier sees 0 rows for uca in downline_monthly_sales_totals');
select pg_temp.as_login(6);
select is((select count(*)::int from public.downline_monthly_sales_totals()), 0,
  'candidate Cal sees 0 rows total in downline_monthly_sales_totals');

select pg_temp.as_postgres();
select is(has_function_privilege('anon', 'public.downline_monthly_sales_totals()', 'execute'), false,
  'anon cannot execute downline_monthly_sales_totals');
select is((select count(*)::int from pg_proc p join pg_namespace n on n.oid = p.pronamespace,
             lateral aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
            where n.nspname = 'public' and p.proname = 'downline_monthly_sales_totals' and a.grantee = 0), 0,
  'PUBLIC has no execute grant on downline_monthly_sales_totals');
select is(has_function_privilege('authenticated', 'public.downline_monthly_sales_totals()', 'execute'), true,
  'authenticated can execute downline_monthly_sales_totals');

-- ===========================================================================
-- SECTION 5: Reversible Contact Archive (A5)
-- ===========================================================================
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id = 'uca';

-- Archive & restore lifecycle + archived_by auto-stamping & preservation
select is(pg_temp.run_as(2, $$update public.people set archived_at = now() where id = 'uc_c1'$$),
  'rows=1', 'A5: Alex archives contact uc_c1');
select is(pg_temp.q($$select (archived_at is not null)::text || ':' || coalesce(archived_by, 'NULL') from public.people where id = 'uc_c1'$$),
  'true:uca', 'A5: archiving auto-stamps archived_by = caller (uca)');
select is(pg_temp.run_as(1, $$update public.people set notes = 'Edited while archived' where id = 'uc_c1'$$),
  'rows=1', 'A5: editing an archived contact keeps it archived');
select is(pg_temp.q($$select coalesce(archived_by, 'NULL') from public.people where id = 'uc_c1'$$),
  'uca', 'A5: editing an already-archived contact preserves original archived_by');
select is(pg_temp.try_as(2, $$update public.people set archived_at = null, archived_by = 'ucl' where id = 'uc_c1'$$),
  '23514', 'A5: explicit bogus restore (archived_at=null, archived_by=ucl) still fails people_archived_pair');
select is(pg_temp.run_as(2, $$update public.people set archived_at = null where id = 'uc_c1'$$),
  'rows=1', 'A5: Alex restores contact uc_c1 with simple set archived_at = null');
select is(pg_temp.q($$select (archived_at is null)::text || ':' || coalesce(archived_by, 'NULL') from public.people where id = 'uc_c1'$$),
  'true:NULL', 'A5: restoring automatically clears archived_by to null');

select is(pg_temp.run_as(1, $$update public.people set archived_at = now() where id = 'uc_c1'$$),
  'rows=1', 'A5: upline Lena archives uc_c1 under default edit access');
select is(pg_temp.q($$select coalesce(archived_by, 'NULL') from public.people where id = 'uc_c1'$$),
  'ucl', 'A5: upline archiving stamps archived_by = ucl');
select is(pg_temp.run_as(1, $$update public.people set archived_at = null where id = 'uc_c1'$$),
  'rows=1', 'A5: upline Lena restores uc_c1');

-- people_archived_pair rejects explicit bogus (archived_at=null, archived_by='...')
select is(pg_temp.try_as(2, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, archived_at, archived_by)
  values ('uc-bad-pair', 'ucw', 'Bad Pair', 'contact', 'uca', null, 'uca')$$),
  '23514', 'A5: people_archived_pair rejects insert with archived_at=null and archived_by set');
select is(pg_temp.try_as(2, $$update public.people set archived_at = null, archived_by = 'uca' where id = 'uc_c1'$$),
  '23514', 'A5: people_archived_pair rejects update setting archived_by when archived_at is null');

-- Reject archiving registered team members (23514) and self-archiving (42501)
select is(pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uca'$$),
  '23514', 'A5: archiving apprentice throws 23514 (people_archived_contact_only)');
select is(pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'ucb'$$),
  '23514', 'A5: archiving ibo throws 23514 (people_archived_contact_only)');
select is(pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, sponsor_id, archived_at)
  values ('uc-arch-tm', 'ucw', 'Bad Team Arch', 'apprentice', 'ucl', now())$$),
  '23514', 'A5: inserting archived apprentice throws 23514');
select is(pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'ucl'$$),
  '42501', 'A5: self-archiving throws 42501');

-- Promoting an archived contact clears archived_at & archived_by (both move_pipeline_card and direct update)
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at, archived_by) values
  ('uc_arch_p1', 'ucw', 'Arch Promo 1', 'prospect', 'uca', 'uca', now(), 'uca'),
  ('uc_arch_p2', 'ucw', 'Arch Promo 2', 'prospect', 'uca', 'uca', now(), 'uca');
select is(pg_temp.run_as(2, $$select public.move_pipeline_card('uc_arch_p1', 'registered', 'uc-mv-arch-reg')$$),
  'rows=1', 'A5: move_pipeline_card promotes archived contact to registered');
select is(pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') || ':' || coalesce(archived_at::text, 'NULL') || ':' || coalesce(archived_by, 'NULL') from public.people where id = 'uc_arch_p1'$$),
  'apprentice:NULL:NULL:NULL', 'A5: promoting via move_pipeline_card clears archived_at and archived_by');
select is(pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice' where id = 'uc_arch_p2'$$),
  'rows=1', 'A5: direct promotion of archived contact succeeds');
select is(pg_temp.q($$select biz_class || ':' || coalesce(archived_at::text, 'NULL') || ':' || coalesce(archived_by, 'NULL') from public.people where id = 'uc_arch_p2'$$),
  'apprentice:NULL:NULL', 'A5: people_guard clears archived_at and archived_by on Contact -> Team promotion');

-- Candidate & upline_privacy enforcement on archive/restore
select is(pg_temp.try_as(6, $$update public.people set archived_at = now() where id = 'ucc'$$),
  '42501', 'A5: candidate cannot archive self');
select is(pg_temp.try_as(6, $$update public.people set archived_at = now() where id = 'uc_co'$$),
  'rows=0', 'A5: candidate cannot archive invisible contact uc_co');

select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access)
  values ('uca', 'ucw', 'view', 'view')$$);
select is(pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_k1'$$),
  'rows=0', 'A5: view-only upline cannot archive downline contact');
select pg_temp.run_as(2, $$update public.people set archived_at = now() where id = 'uc_k1'$$);
select is(pg_temp.try_as(1, $$update public.people set archived_at = null where id = 'uc_k1'$$),
  'rows=0', 'A5: view-only upline cannot restore downline contact');

-- Active agent list exclusions & restoration + historical sales preservation
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id = 'uca';
select pg_temp.run_as(2, $$update public.people set archived_at = now() where id in ('uc_p1', 'uc_k1', 'uc_dual')$$);

select pg_temp.as_connector(2, 2);
select is(position('uc_p1' in pg_temp.ids_from(public.agent_list_prospects(), 'prospects', array['id']))
  + position('uc_dual' in pg_temp.ids_from(public.agent_list_prospects(), 'prospects', array['id']))
  + position('uc_k1' in pg_temp.ids_from(public.agent_list_customers(p_mine_only => true), 'customers', array['id']))
  + position('uc_dual' in pg_temp.ids_from(public.agent_list_customers(p_mine_only => true), 'customers', array['id'])),
  0, 'A5: archived contacts are excluded from agent_list_prospects and agent_list_customers');
select is(position('uc_p1' in pg_temp.ids_from(public.agent_list_cards('all', p_mine_only => true), 'cards', array['person', 'id']))
  + position('uc_k1' in pg_temp.ids_from(public.agent_list_cards('all', p_mine_only => true), 'cards', array['person', 'id']))
  + position('uc_dual' in pg_temp.ids_from(public.agent_list_cards('all', p_mine_only => true), 'cards', array['person', 'id']))
  + (public.agent_list_card_tasks(p_status => 'open', p_assigned => 'all') ->> 'total')::int
  + (public.agent_whoami() ->> 'open_tasks')::int,
  0, 'A5: archived contacts are excluded from agent_list_cards, agent_list_card_tasks, and whoami open_tasks');

-- Historical sales preservation when customer uc_k1 is archived (both detailed and totals_only)
select pg_temp.as_login(1);
select is((select count(*)::int from public.sales where customer_id = 'uc_k1')::text || '|'
  || (select total_pv::text || ':' || total_amount::text || ':' || sale_count::text
        from public.downline_monthly_sales_totals() where person_id = 'uca' and month = '2026-10'),
  '3|225.00:650.00:3', 'A5: archiving uc_k1 preserves historical sales and exact downline_monthly_sales_totals under detailed');
select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, sales_access) values ('uca', 'ucw', 'totals_only')$$);
select pg_temp.as_login(1);
select is((select total_pv::text || ':' || total_amount::text || ':' || sale_count::text
             from public.downline_monthly_sales_totals() where person_id = 'uca' and month = '2026-10'),
  '225.00:650.00:3', 'A5: archived uc_k1 historical sales stay exact in downline_monthly_sales_totals under totals_only');

-- Restore archived contacts and confirm they reappear in active agent lists
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id = 'uca';
select pg_temp.run_as(2, $$update public.people set archived_at = null where id in ('uc_p1', 'uc_k1', 'uc_dual')$$);
select pg_temp.as_connector(2, 2);
select ok(position('uc_p1' in pg_temp.ids_from(public.agent_list_prospects(), 'prospects', array['id'])) > 0
  and position('uc_k1' in pg_temp.ids_from(public.agent_list_customers(p_mine_only => true), 'customers', array['id'])) > 0
  and position('uc_dual' in pg_temp.ids_from(public.agent_list_cards('all', p_mine_only => true), 'cards', array['person', 'id'])) > 0,
  'A5: restoring archived contacts brings them back to active agent lists');

-- ===========================================================================
-- SECTION 6: customer_person_counts() funnel counts
-- ===========================================================================
select pg_temp.as_postgres();
delete from public.customer_moves where owner_id = 'uca';
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_f1', 'ucw', 'Funnel One',   'contact', 'uca', 'uca'),
  ('uc_f2', 'ucw', 'Funnel Two',   'contact', 'uca', 'uca'),
  ('uc_f3', 'ucw', 'Funnel Three', 'contact', 'uca', 'uca'),
  ('uc_f4', 'ucw', 'Funnel Four',  'contact', 'uca', 'uca'),
  ('uc_fx', 'ucw', 'Funnel Xav',   'contact', 'ucx', 'ucx');

select pg_temp.as_login(2);
-- uc_f1 straight to on_ditto -> counts in all 4
select public.move_customer_card('uc_f1', 'on_ditto', 'uc-fm-1');
-- uc_f2 contact -> first_meeting -> not_now -> contact -> deduplicated in contact & first_meeting
select public.move_customer_card('uc_f2', 'contact', 'uc-fm-2a');
select public.move_customer_card('uc_f2', 'first_meeting', 'uc-fm-2b');
select public.move_customer_card('uc_f2', 'not_now', 'uc-fm-2c');
select public.move_customer_card('uc_f2', 'contact', 'uc-fm-2d');
-- uc_f3 contact -> first_sale -> referral_source -> contact, first_meeting, first_sale
select public.move_customer_card('uc_f3', 'contact', 'uc-fm-3a');
select public.move_customer_card('uc_f3', 'first_sale', 'uc-fm-3b');
select public.move_customer_card('uc_f3', 'referral_source', 'uc-fm-3c');
-- uc_f4 outcomes only -> 0 counts
select public.move_customer_card('uc_f4', 'not_now', 'uc-fm-4a');
select public.move_customer_card('uc_f4', 'not_interested', 'uc-fm-4b');
select public.move_customer_card('uc_f4', 'do_not_contact', 'uc-fm-4c');

select pg_temp.as_login(5);
select public.move_customer_card('uc_fx', 'first_sale', 'uc-fm-x1');

select pg_temp.as_login(2);
select is(array[public.customer_band_index('contact'), public.customer_band_index('first_meeting'),
                public.customer_band_index('first_sale'), public.customer_band_index('on_ditto')],
  array[0, 1, 2, 3], 'customer_band_index maps active bands to 0..3');
select is(array[public.customer_band_index('start'), public.customer_band_index('out')],
  array[null::int, null::int], 'customer_band_index returns null for start and out');
select is((select contact || ':' || first_meeting || ':' || first_sale || ':' || on_ditto
             from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))
            where owner_id = 'uca'),
  '3:3:2:1', 'customer_person_counts counts unique people per funnel stage and excludes outcomes');
select is((select contact || ':' || first_meeting || ':' || first_sale || ':' || on_ditto
             from public.customer_person_counts(array['uca'], (select today - 10 from uct), (select today - 1 from uct))
            where owner_id = 'uca'),
  '0:0:0:0', 'customer_person_counts respects date window');

select pg_temp.as_login(1);
select is((select count(*)::int from public.customer_person_counts(array['uca', 'ucx'], (select today from uct), (select today from uct))),
  1, 'upline Lena sees only visible owners in customer_person_counts');
select is((select contact || ':' || first_meeting || ':' || first_sale || ':' || on_ditto
             from public.customer_person_counts(array['uca', 'ucx'], (select today from uct), (select today from uct))
            where owner_id = 'uca'),
  '3:3:2:1', 'upline Lena sees Alex''s exact customer funnel counts');

-- Stat share lets Lena inspect Xavier's customer funnel counts
select pg_temp.run_as(5, $$insert into public.stat_shares (owner_id, viewer_id, workspace_id) values ('ucx', 'ucl', 'ucw')$$);
select pg_temp.as_login(1);
select is((select contact || ':' || first_meeting || ':' || first_sale || ':' || on_ditto
             from public.customer_person_counts(array['ucx'], (select today from uct), (select today from uct))
            where owner_id = 'ucx'),
  '1:1:1:0', 'stat_shares grants Lena customer_person_counts visibility for Xavier');

select pg_temp.as_login(6);
select is((select count(*)::int from public.customer_person_counts(array['uca', 'ucl'], (select today from uct), (select today from uct))),
  0, 'candidate Cal sees 0 rows in customer_person_counts');

select pg_temp.as_postgres();
select is(has_function_privilege('anon', 'public.customer_person_counts(text[], date, date)', 'execute'), false,
  'anon cannot execute customer_person_counts');

-- ===========================================================================
-- SECTION 7: Team + Personal Monthly Goals on pipeline_team_settings
-- ===========================================================================
select has_column('public', 'pipeline_team_settings', col, 'pipeline_team_settings has column ' || col)
  from unnest(array['mg1_goal', 'customer_meeting_goal', 'personal_mg1_goal', 'personal_customer_meeting_goal']) col;

select is(pg_temp.run_as(2, $$insert into public.pipeline_team_settings
  (person_id, workspace_id, mg1_goal, customer_meeting_goal, personal_mg1_goal, personal_customer_meeting_goal)
  values ('uca', 'ucw', 1, 1, 1, 1)$$), 'rows=1', 'all 4 monthly goals accept lower bound 1');
select is(pg_temp.run_as(2, $$update public.pipeline_team_settings
  set mg1_goal = 9999, customer_meeting_goal = 9999, personal_mg1_goal = 9999, personal_customer_meeting_goal = 9999
  where person_id = 'uca'$$), 'rows=1', 'all 4 monthly goals accept upper bound 9999');
select is(pg_temp.run_as(2, $$update public.pipeline_team_settings
  set mg1_goal = null, customer_meeting_goal = null, personal_mg1_goal = null, personal_customer_meeting_goal = null
  where person_id = 'uca'$$), 'rows=1', 'all 4 monthly goals accept null');
select is(pg_temp.run_as(2, $$update public.pipeline_team_settings
  set mg1_goal = 40, customer_meeting_goal = 25, personal_mg1_goal = 12, personal_customer_meeting_goal = 8
  where person_id = 'uca'$$), 'rows=1', 'all 4 monthly goals store realistic values');

-- Out-of-range values rejected with 23514 on all 4 columns (12 tests)
select is(pg_temp.try_as(2, format($$update public.pipeline_team_settings set %I = %s where person_id = 'uca'$$, col, val)),
  '23514', col || ' rejects out-of-range value ' || val)
  from unnest(array['mg1_goal', 'customer_meeting_goal', 'personal_mg1_goal', 'personal_customer_meeting_goal']) col
  cross join unnest(array[0, -1, 10000]) val;

-- Owner-only writes (5 tests)
select is(pg_temp.try_as(1, $$insert into public.pipeline_team_settings (person_id, workspace_id, personal_mg1_goal) values ('ucb', 'ucw', 10)$$),
  '42501', 'upline Lena cannot insert pipeline_team_settings for Bea');
select is(pg_temp.try_as(1, $$update public.pipeline_team_settings set personal_mg1_goal = 99 where person_id = 'uca'$$),
  'rows=0', 'upline Lena cannot update Alex''s pipeline_team_settings');
select is(pg_temp.try_as(1, $$delete from public.pipeline_team_settings where person_id = 'uca'$$),
  'rows=0', 'upline Lena cannot delete Alex''s pipeline_team_settings');
select is(pg_temp.try_as(3, $$update public.pipeline_team_settings set personal_mg1_goal = 99 where person_id = 'uca'$$),
  'rows=0', 'downline Bea cannot update Alex''s pipeline_team_settings');
select is(pg_temp.try_as(6, $$insert into public.pipeline_team_settings (person_id, workspace_id, personal_mg1_goal) values ('ucc', 'ucw', 5)$$),
  '42501', 'candidate Cal cannot insert own pipeline_team_settings');

-- Read visibility: upline & downline read, crossline & candidate blocked (4 tests)
select pg_temp.as_login(1);
select is((select mg1_goal || ':' || customer_meeting_goal || ':' || personal_mg1_goal || ':' || personal_customer_meeting_goal
             from public.pipeline_team_settings where person_id = 'uca'),
  '40:25:12:8', 'upline Lena reads Alex''s team and personal goals');
select pg_temp.as_login(3);
select is((select mg1_goal || ':' || customer_meeting_goal || ':' || personal_mg1_goal || ':' || personal_customer_meeting_goal
             from public.pipeline_team_settings where person_id = 'uca'),
  '40:25:12:8', 'downline Bea reads Alex''s team and personal goals');
select pg_temp.as_login(5);
select is((select count(*)::int from public.pipeline_team_settings where person_id = 'uca'),
  0, 'crossline Xavier cannot read Alex''s goals');
select pg_temp.as_login(6);
select is((select count(*)::int from public.pipeline_team_settings),
  0, 'candidate Cal reads 0 rows in pipeline_team_settings');

-- ===========================================================================
-- SECTION 8: Hardening Regressions (D-1 through D-11b)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- D-1: Post-registration Tier-1 Team cards exempt from upline_recruiting_access
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca');
insert into auth.users (instance_id, id, aud, role, email) values
  ('00000000-0000-0000-0000-000000000000', pg_temp.login(7), 'authenticated', 'authenticated', 'uc-test-7@uc.test');
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_bo', 'ucw', 'Bo Onboard', 'apprentice', 'uca', null, (select today from uct));
insert into public.members (workspace_id, person_id, user_id, role) values
  ('ucw', 'uc_bo', pg_temp.login(7), 'member');
insert into public.pipeline_steps (id, workspace_id, owner_id, band, label, position) values
  ('uc-post-1', 'ucw', 'ucl', 'registered', 'Activated', 0);
insert into public.pipeline_cards (person_id, workspace_id, column_id, entered_at) values
  ('uc_bo', 'ucw', 'registered', now());
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id) values
  ('uc-bo-t1', 'ucw', 'uc_bo', 'Onboard call', 'uc_bo');

select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access)
  values ('uca', 'ucw', 'edit', 'view')$$);

-- 1..4: Registered apprentice Bo manages own post-reg card tasks/notes; invalid move raises 22023
select is(pg_temp.run_as(7, $$insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
  values ('uc-bo-t2', 'ucw', 'uc_bo', 'Self task', 'uc_bo')$$),
  'rows=1', 'D-1: registered apprentice Bo adds task on own post-reg card under sponsor recruiting_access=view');
select is(pg_temp.run_as(7, $$update public.card_tasks set done = true where id = 'uc-bo-t1'$$),
  'rows=1', 'D-1: registered apprentice Bo ticks task on own post-reg card under sponsor recruiting_access=view');
select is(pg_temp.run_as(7, $$insert into public.card_notes (id, workspace_id, person_id, body)
  values ('uc-bo-n1', 'ucw', 'uc_bo', 'Self note')$$),
  'rows=1', 'D-1: registered apprentice Bo adds note on own post-reg card under sponsor recruiting_access=view');
select is(pg_temp.try_as(7, $$select public.move_pipeline_card('uc_bo', 'not_now')$$),
  '22023', 'D-1: registered self-move to not_now raises 22023 (not 42501) under sponsor recruiting_access=view');

-- 5..8: Upline Lena manages tasks, notes, moves, and agent_complete_card_task on Bo under recruiting_access=view
select is(pg_temp.run_as(1, $$insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
  values ('uc-bo-t3', 'ucw', 'uc_bo', 'Upline task', 'ucl')$$),
  'rows=1', 'D-1: upline Lena adds task on registered Bo under sponsor recruiting_access=view');
select is(pg_temp.run_as(1, $$insert into public.card_notes (id, workspace_id, person_id, body)
  values ('uc-bo-n2', 'ucw', 'uc_bo', 'Upline coaching note')$$),
  'rows=1', 'D-1: upline Lena adds note on registered Bo under sponsor recruiting_access=view');
select is(pg_temp.run_as(1, $$select public.move_pipeline_card('uc_bo', 'uc-post-1', 'uc-mv-bo1')$$),
  'rows=1', 'D-1: upline Lena moves registered Bo to post-reg step under sponsor recruiting_access=view');
select pg_temp.as_connector(1, 1);
select is(coalesce(public.agent_complete_card_task('uc-bo-t1', false) ->> 'error', 'OK') || ':'
  || pg_temp.q($$select done::text from public.card_tasks where id = 'uc-bo-t1'$$),
  'OK:false', 'D-1: agent_complete_card_task succeeds on registered Bo under sponsor recruiting_access=view');

-- 9..11: Even under sponsor recruiting_access=private, Bo, Lena, and Deputy Dee keep Tier-1 onboarding access
select pg_temp.run_as(2, $$update public.upline_privacy set recruiting_access = 'private' where person_id = 'uca'$$);
select is(pg_temp.run_as(1, $$update public.card_tasks set done = true where id = 'uc-bo-t1'$$),
  'rows=1', 'D-1: upline Lena ticks task on registered Bo under sponsor recruiting_access=private');
select is(pg_temp.run_as(4, $$select public.move_pipeline_card('uc_bo', 'registered', 'uc-mv-bo2')$$),
  'rows=1', 'D-1: deputy Dee moves registered Bo under sponsor recruiting_access=private');
select is(pg_temp.run_as(7, $$insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
  values ('uc-bo-t4', 'ucw', 'uc_bo', 'Self task under private', 'uc_bo')$$),
  'rows=1', 'D-1: registered Bo adds task on own post-reg card under sponsor recruiting_access=private');

-- ---------------------------------------------------------------------------
-- D-2: Logged-in Candidates can update own profile while protected columns stay blocked
-- ---------------------------------------------------------------------------
-- 12..19
select is(pg_temp.run_as(6, $$update public.people set phone = '555-0199' where id = 'ucc'$$),
  'rows=1', 'D-2: logged-in candidate Cal updates own phone under default privacy');
select is(pg_temp.q($$select phone from public.people where id = 'ucc'$$),
  '555-0199', 'D-2: candidate Cal phone update persisted');
select pg_temp.run_as(1, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access)
  values ('ucl', 'ucw', 'private', 'private')$$);
select is(pg_temp.run_as(6, $$update public.people set location = 'Austin, TX' where id = 'ucc'$$),
  'rows=1', 'D-2: logged-in candidate Cal updates own location even when sponsor sets private');
select is(pg_temp.try_as(6, $$update public.people set biz_class = 'apprentice' where id = 'ucc'$$),
  '42501', 'D-2: candidate Cal still blocked from changing own biz_class');
select is(pg_temp.try_as(6, $$update public.people set sponsor_id = 'uca' where id = 'ucc'$$),
  '42501', 'D-2: candidate Cal still blocked from changing own sponsor_id');
select is(pg_temp.try_as(6, $$update public.people set owner_id = 'uca' where id = 'ucc'$$),
  '42501', 'D-2: candidate Cal still blocked from changing own owner_id');
select is(pg_temp.try_as(6, $$update public.people set archived_at = now() where id = 'ucc'$$),
  '42501', 'D-2: candidate Cal still blocked from self-archiving');
select is(pg_temp.try_as(6, $$update public.people set phone = '555-9999' where id = 'uc_co'$$),
  'rows=0', 'D-2: candidate Cal cannot update another contact');
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id = 'ucl';

-- ---------------------------------------------------------------------------
-- D-3: Cross-track privilege escalation blocked on pure contact/customer
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_pure_c', 'ucw', 'Pure Contact',  'contact',  'uca', 'uca'),
  ('uc_pure_k', 'ucw', 'Pure Customer', 'customer', 'uca', 'uca');
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$);

-- 20..26
select is(pg_temp.try_as(1, $$select public.move_pipeline_card('uc_pure_k', 'contact')$$),
  '42501', 'D-3: upline cannot hijack view-only pure customer via move_pipeline_card');
select is(pg_temp.try_as(1, $$select public.move_pipeline_card('uc_pure_c', 'contact')$$),
  '42501', 'D-3: upline cannot hijack view-only pure contact via move_pipeline_card');
select pg_temp.as_connector(1, 1);
select is(public.agent_move_pipeline_card('uc_pure_k', 'contact') ->> 'error',
  'Contacts for this person are view-only. Nothing was changed.',
  'D-3: agent_move_pipeline_card refuses view-only pure customer with friendly JSON error');
select is(pg_temp.q($$select result from public.agent_audit where tool = 'move_pipeline_card' order by at desc, id desc limit 1$$),
  'refused: contacts for this person are view-only',
  'D-3: agent_move_pipeline_card records exact view-only refusal in agent_audit');
select is(public.agent_move_pipeline_card('uc_pure_c', 'contact') ->> 'error',
  'Contacts for this person are view-only. Nothing was changed.',
  'D-3: agent_move_pipeline_card refuses view-only pure contact');
select is(pg_temp.try_as(1, $$insert into public.pipeline_cards (person_id, workspace_id, column_id)
  values ('uc_pure_k', 'ucw', 'contact')$$),
  '42501', 'D-3: direct pipeline_cards INSERT for view-only pure customer rejected with 42501');
select is(pg_temp.q($$select count(*)::text from public.pipeline_cards where person_id in ('uc_pure_k', 'uc_pure_c')$$) || ':'
  || pg_temp.try_as(1, $$update public.people set notes = 'hijacked' where id = 'uc_pure_k'$$),
  '0:rows=0', 'D-3: no pipeline_cards row created and pure customer remains uneditable by upline');

-- ---------------------------------------------------------------------------
-- D-4: pipeline_step_cancellations RLS & step_card_visible() privacy
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_login(2);
insert into public.pipeline_step_cancellations (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by) values
  ('uc-sc-rec',  'ucw', 'recruiting', 'uc_dual', 'uca', 'first_meeting', 'no_show', 'uca'),
  ('uc-sc-cust', 'ucw', 'customer',   'uc_dual', 'uca', 'first_meeting', 'they_cancelled', 'uca'),
  ('uc-sc-bo',   'ucw', 'recruiting', 'uc_bo',   'uca', 'registered',    'unreachable', 'uca');

-- 27..35
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is((select count(*)::int from public.pipeline_step_cancellations where id = 'uc-sc-cust')::text || ':'
  || public.step_card_visible('customer', 'uc_dual')::text,
  '0:false', 'D-4: contacts_access=private hides customer cancellation and step_card_visible(customer) is false');

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is((select count(*)::int from public.pipeline_step_cancellations where id = 'uc-sc-rec')::text || ':'
  || public.step_card_visible('recruiting', 'uc_dual')::text,
  '0:false', 'D-4: recruiting_access=private hides recruiting cancellation and step_card_visible(recruiting) is false');
select is(pg_temp.try_as(1, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by)
  values ('uc-sc-blk1', 'ucw', 'recruiting', 'uc_dual', 'uca', 'first_meeting', 'no_show', 'ucl')$$),
  '42501', 'D-4: upline cannot insert recruiting cancellation on private recruiting track of dual-board contact');
select pg_temp.as_login(1);
select is((select count(*)::int from public.pipeline_step_cancellations where id = 'uc-sc-bo')::text || ':'
  || public.step_card_visible('recruiting', 'uc_bo')::text,
  '1:true', 'D-4: registered Tier-1 uc_bo cancellation remains visible under sponsor recruiting_access=private');
select is(pg_temp.try_as(1, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by)
  values ('uc-sc-bo2', 'ucw', 'recruiting', 'uc_bo', 'uca', 'registered', 'no_show', 'ucl')$$),
  'rows=1', 'D-4: upline can insert recruiting cancellation on registered Tier-1 uc_bo under recruiting_access=private');

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is((select count(*)::int from public.pipeline_step_cancellations where id in ('uc-sc-rec', 'uc-sc-cust')),
  2, 'D-4: upline reads both cancellations under view-only privacy');
select is(pg_temp.try_as(1, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by)
  values ('uc-sc-blk2', 'ucw', 'customer', 'uc_dual', 'uca', 'first_meeting', 'no_show', 'ucl')$$),
  '42501', 'D-4: upline cannot insert customer cancellation under contacts_access=view');
select is(pg_temp.try_as(1, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by)
  values ('uc-sc-blk3', 'ucw', 'recruiting', 'uc_dual', 'uca', 'first_meeting', 'no_show', 'ucl')$$),
  '42501', 'D-4: upline cannot insert recruiting cancellation under recruiting_access=view');

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(pg_temp.try_as(1, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by)
  values ('uc-sc-ok', 'ucw', 'customer', 'uc_dual', 'uca', 'first_meeting', 'no_show', 'ucl')$$),
  'rows=1', 'D-4: upline can insert customer cancellation when contacts_access=edit');

-- ---------------------------------------------------------------------------
-- D-5: Non-space whitespace (\t, \n, \r) trimmed on p_revisit_note (both boards)
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_ws', 'ucw', 'Whitespace Test', 'contact', 'uca', 'uca');

-- 36..41
select pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_ws', 'not_now', 'uc-ws-r1', p_revisit_at => %L::date, p_revisit_note => E'   \t\r\n  ')$$, (select today + 30 from uct)));
select is(pg_temp.q($$select coalesce(revisit_note, 'NULL') from public.pipeline_cards where person_id = 'uc_ws'$$),
  'NULL', 'D-5: recruiting whitespace-only revisit_note (tabs/newlines/CR) normalizes to NULL');
select pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_ws', 'not_now', 'uc-ws-r2', p_revisit_at => %L::date, p_revisit_note => 'note')$$, (select today + 30 from uct)));
select is(pg_temp.try_as(2, format($$select public.move_pipeline_card('uc_ws', 'not_now', p_revisit_at => %L::date, p_revisit_note => E'\tnote\r\n')$$, (select today + 30 from uct))),
  '22023', 'D-5: recruiting same-column note -> tab/newline-wrapped note raises 22023');
select pg_temp.run_as(2, format($$select public.move_pipeline_card('uc_ws', 'not_now', 'uc-ws-r3', p_revisit_at => %L::date, p_revisit_note => E'\t  \n')$$, (select today + 30 from uct)));
select is(pg_temp.q($$select coalesce(revisit_note, 'NULL') from public.pipeline_cards where person_id = 'uc_ws'$$),
  'NULL', 'D-5: recruiting clearing revisit_note via tabs/newlines normalizes to NULL');

select pg_temp.run_as(2, format($$select public.move_customer_card('uc_ws', 'not_interested', 'uc-ws-c1', p_revisit_at => %L::date, p_revisit_note => E'  \t\n\r ')$$, (select today + 30 from uct)));
select is(pg_temp.q($$select coalesce(revisit_note, 'NULL') from public.customer_cards where entry_id = 'uc_ws'$$),
  'NULL', 'D-5: customer whitespace-only revisit_note (tabs/newlines/CR) normalizes to NULL');
select pg_temp.run_as(2, format($$select public.move_customer_card('uc_ws', 'not_interested', 'uc-ws-c2', p_revisit_at => %L::date, p_revisit_note => 'cnote')$$, (select today + 30 from uct)));
select is(pg_temp.try_as(2, format($$select public.move_customer_card('uc_ws', 'not_interested', p_revisit_at => %L::date, p_revisit_note => E'\tcnote\n')$$, (select today + 30 from uct))),
  '22023', 'D-5: customer same-column cnote -> tab/newline-wrapped cnote raises 22023');
select pg_temp.run_as(2, format($$select public.move_customer_card('uc_ws', 'not_interested', 'uc-ws-c3', p_revisit_at => %L::date, p_revisit_note => E'\r\n\t')$$, (select today + 30 from uct)));
select is(pg_temp.q($$select coalesce(revisit_note, 'NULL') from public.customer_cards where entry_id = 'uc_ws'$$),
  'NULL', 'D-5: customer clearing revisit_note via CR/LF/tab normalizes to NULL');

-- ---------------------------------------------------------------------------
-- D-6: Cross-workspace & crossline isolation on direct SECURITY DEFINER RPCs
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('ucz_p', 'ucz', 'Zed Prospect',    'prospect', 'ucz1', 'ucz1'),
  ('ucx_p', 'ucw', 'Xavier Prospect', 'prospect', 'ucx',  'ucx');
insert into public.pipeline_cards (person_id, workspace_id, column_id, entered_at) values
  ('ucz_p', 'ucz', 'contact', now()),
  ('ucx_p', 'ucw', 'contact', now());
insert into public.upline_privacy (person_id, workspace_id, contacts_access, sales_access, recruiting_access) values
  ('ucx', 'ucw', 'view', 'totals_only', 'view');

-- 42..50
select pg_temp.as_login(1);
select is(public.person_on_recruiting('ucz_p'), false, 'D-6: cross-workspace person_on_recruiting returns false');
select is(public.person_on_recruiting('ucx_p'), false, 'D-6: crossline person_on_recruiting returns false');
select is(public.can_edit_contact('ucz1', 'ucz_p', 'prospect'), false, 'D-6: cross-workspace can_edit_contact returns false');
select is(public.can_edit_contact('ucx', 'ucx_p', 'prospect'), false, 'D-6: crossline can_edit_contact returns false');
select is(public.upline_contacts_access('ucx') || ':' || public.upline_sales_access('ucx') || ':' || public.upline_recruiting_access('ucx'),
  'private:totals_only:private', 'D-6: crossline upline_*_access does not leak non-visible privacy flags');
select is(public.upline_contacts_access('ucz1'), 'private', 'D-6: cross-workspace upline_contacts_access fails closed');
select is(coalesce(app_private.step_card_owner('recruiting', 'ucx_p'), 'NULL') || ':' || coalesce(app_private.step_card_owner('recruiting', 'ucz_p'), 'NULL'),
  'NULL:NULL', 'D-6: step_card_owner returns NULL for crossline and cross-workspace cards');
select is(coalesce(public.contact_team_owner('ucx_p'), 'NULL') || ':' || coalesce(public.contact_team_owner('ucz_p'), 'NULL'),
  'NULL:NULL', 'D-6: contact_team_owner returns NULL for crossline and cross-workspace contacts');
select is(public.board_card_access('recruiting', 'ucx_p', false)::text || ':' || public.board_card_access('recruiting', 'ucz_p', false)::text,
  'false:false', 'D-6: board_card_access returns false for crossline and cross-workspace cards');

-- ---------------------------------------------------------------------------
-- D-7: Direct UPDATE on pipeline_cards / customer_cards cannot bypass revisit invariant
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_ws', 'do_not_contact', 'uc-d7-r1')$$);
select pg_temp.run_as(2, $$select public.move_customer_card('uc_ws', 'first_meeting', 'uc-d7-c1')$$);
select pg_temp.run_as(2, $$select public.move_customer_card('uc_c1', 'not_now', 'uc-d7-c2', p_revisit_note => 'Follow up later')$$);

-- 51..56
select is(pg_temp.try_as(2, format($$update public.pipeline_cards set revisit_at = %L::date, revisit_note = 'bypass' where person_id = 'uc_ws'$$, (select today + 10 from uct))),
  '42501', 'D-7: client direct UPDATE setting revisit_at on do_not_contact pipeline_card rejected (42501)');
select is(pg_temp.try_as(2, format($$update public.customer_cards set revisit_at = %L::date, revisit_note = 'bypass' where entry_id = 'uc_ws'$$, (select today + 10 from uct))),
  '42501', 'D-7: client direct UPDATE setting revisit_at on active customer_card rejected (42501)');
select is(pg_temp.try_as(2, $$update public.pipeline_cards set revisit_note = 'sneaky' where person_id = 'uc_c1'$$),
  '42501', 'D-7: client direct UPDATE changing revisit_note on not_now pipeline_card rejected (42501)');
select is(pg_temp.try_as(2, $$update public.customer_cards set revisit_note = 'sneaky' where entry_id = 'uc_c1'$$),
  '42501', 'D-7: client direct UPDATE changing revisit_note on not_now customer_card rejected (42501)');
select pg_temp.as_postgres();
select is(pg_temp.try(format($$update public.pipeline_cards set revisit_at = %L::date where person_id = 'uc_ws'$$, (select today + 10 from uct))),
  '23514', 'D-7: pipeline_cards_revisit_column_check rejects revisit_at on do_not_contact even as postgres');
select is(pg_temp.try($$update public.customer_cards set revisit_note = 'bad' where entry_id = 'uc_ws'$$),
  '23514', 'D-7: customer_cards_revisit_column_check rejects revisit_note on active column even as postgres');

-- ---------------------------------------------------------------------------
-- D-8: customer_person_counts() deduplicates duplicate p_owner_ids
-- ---------------------------------------------------------------------------
-- 57..58 (uc_f1, uc_f2, uc_f3, and uc_ws moved to active bands today -> 4:4:2:1; uc_c1 not_now excluded)
select pg_temp.as_login(2);
select is((select contact || ':' || first_meeting || ':' || first_sale || ':' || on_ditto
             from public.customer_person_counts(array['uca', 'uca'], (select today from uct), (select today from uct))
            where owner_id = 'uca'),
  (select contact || ':' || first_meeting || ':' || first_sale || ':' || on_ditto
     from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))
    where owner_id = 'uca'),
  'D-8: duplicate p_owner_ids [uca, uca] matches exact single-counted totals');
select is((select count(*)::text || '|' || max(contact || ':' || first_meeting || ':' || first_sale || ':' || on_ditto)
             from public.customer_person_counts(array['uca', 'uca', 'uca'], (select today from uct), (select today from uct))),
  '1|4:4:2:1', 'D-8: triplicate p_owner_ids returns 1 row with exact totals 4:4:2:1');

-- ---------------------------------------------------------------------------
-- D-9: agent_update_card_task refuses unchanged values under view-only privacy
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$);
select pg_temp.as_connector(1, 1);

-- 59..64
select is(public.agent_update_card_task('uc-tr-dual', '{"title": "Recruiting follow-up"}'::jsonb) ->> 'error',
  'You are not allowed to change that task. Nothing was changed.',
  'D-9: agent_update_card_task refuses unchanged recruiting task under view-only privacy');
select ok(pg_temp.q($$select result from public.agent_audit where tool = 'update_card_task' order by at desc, id desc limit 1$$) like 'refused:%',
  'D-9: recruiting update_card_task refusal is recorded in agent_audit');
select is(public.agent_update_card_task('uc-tc-dual', '{"title": "Customer follow-up"}'::jsonb) ->> 'error',
  'You are not allowed to change that task. Nothing was changed.',
  'D-9: agent_update_card_task refuses unchanged customer task under view-only privacy');
select ok(pg_temp.q($$select result from public.agent_audit where tool = 'update_card_task' order by at desc, id desc limit 1$$) like 'refused:%',
  'D-9: customer update_card_task refusal is recorded in agent_audit');
select is(coalesce(public.agent_update_card_task('uc-bo-t1', '{"title": "Onboard call"}'::jsonb) ->> 'error', 'OK') || ':'
  || coalesce(public.agent_update_card_task('uc-bo-t1', '{"title": "Onboard call"}'::jsonb) ->> 'note', ''),
  'OK:Nothing changed: the task already has those values.',
  'D-9: agent_update_card_task still allows no-op on registered Tier-1 card under sponsor recruiting_access=view');
select pg_temp.as_postgres();
select is((select p.prosecdef::text || ':' || has_function_privilege('anon', p.oid, 'execute')::text
             || ':' || has_function_privilege('service_role', p.oid, 'execute')::text
             || ':' || has_function_privilege('authenticated', p.oid, 'execute')::text
             from pg_proc p join pg_namespace n on n.oid = p.pronamespace
            where n.nspname = 'public' and p.proname = 'agent_update_card_task'),
  'false:false:false:true', 'D-9: agent_update_card_task is SECURITY INVOKER with anon/service_role revoked and authenticated granted');

-- ---------------------------------------------------------------------------
-- D-10: Multi-hop candidate-sponsored dual-board contact enforces governing team_owner privacy
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_mh_cand', 'ucw', 'MultiHop Cand', 'prospect', 'uca',        'uca'),
  ('uc_mh_dual', 'ucw', 'MultiHop Dual', 'customer', 'uc_mh_cand', 'uc_mh_cand');
insert into public.pipeline_cards (person_id, workspace_id, column_id, entered_at) values
  ('uc_mh_dual', 'ucw', 'contact', now());
insert into public.customer_cards (entry_id, workspace_id, column_id, entered_at) values
  ('uc_mh_dual', 'ucw', 'contact', now());
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);

-- 65..71
select pg_temp.as_login(1);
select is(public.contact_team_owner('uc_mh_dual'), 'uca',
  'D-10: contact_team_owner resolves governing Tier-1 team_owner across multi-hop chain');
select is(public.list_entry_visible('uc_mh_dual'), false,
  'D-10: list_entry_visible hides multi-hop dual-board contact when governing team_owner sets contacts_access=private');
select is((select count(*)::int from public.customer_cards where entry_id = 'uc_mh_dual')
  + (select count(*)::int from public.card_entry_ids() ce(id) where ce.id = 'uc_mh_dual'),
  0, 'D-10: customer_cards and card_entry_ids hide multi-hop contact under governing team_owner contacts_access=private');
select is((select count(*)::int from public.pipeline_cards where person_id = 'uc_mh_dual'),
  1, 'D-10: multi-hop dual-board recruiting card remains visible under recruiting_access=edit');
select pg_temp.as_connector(1, 1);
select is(position('uc_mh_dual' in pg_temp.ids_from(public.agent_list_cards('customer', p_mine_only => false), 'cards', array['person', 'id']))::text || ':'
  || (public.agent_get_card('uc_mh_dual', 'customer') ->> 'error'),
  '0:No such card among the cards you can see on the customer board.',
  'D-10: agent_list_cards(customer) and agent_get_card(customer) hide multi-hop contact under contacts_access=private');
select pg_temp.as_login(2);
select is(public.list_entry_visible('uc_mh_dual')::text || ':'
  || (select count(*)::text from public.customer_cards where entry_id = 'uc_mh_dual'),
  'true:1', 'D-10: governing team_owner Alex still sees own multi-hop customer card under own contacts_access=private');
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(public.can_edit_contact('uc_mh_cand', 'uc_mh_dual', 'customer')::text || ':'
  || pg_temp.try_as(1, $$select public.move_customer_card('uc_mh_dual', 'first_meeting')$$),
  'false:42501', 'D-10: multi-hop contact edit and customer move blocked under governing team_owner view-only privacy');

-- ---------------------------------------------------------------------------
-- D-11a & D-11b: Move undo DELETE blocked after edit->view downgrade; archived_by preserves NULL
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_d11', 'ucw', 'Undo Privacy Contact', 'contact', 'uca', 'uca');
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_d11', 'first_meeting', 'uc-d11-rm')$$);
select pg_temp.run_as(1, $$select public.move_customer_card('uc_d11', 'first_meeting', 'uc-d11-cm')$$);
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$);

-- 72..77
select is(pg_temp.try_as(1, $$delete from public.pipeline_moves where id = 'uc-d11-rm'$$),
  'rows=0', 'D-11a: upline cannot undo pipeline_moves after privacy downgrades from edit to view');
select is(pg_temp.try_as(1, $$delete from public.customer_moves where id = 'uc-d11-cm'$$),
  'rows=0', 'D-11a: upline cannot undo customer_moves after privacy downgrades from edit to view');
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(pg_temp.try_as(1, $$delete from public.pipeline_moves where id = 'uc-d11-rm'$$),
  'rows=1', 'D-11a: upline can undo pipeline_moves once recruiting_access returns to edit');
select is(pg_temp.try_as(1, $$delete from public.customer_moves where id = 'uc-d11-cm'$$),
  'rows=1', 'D-11a: upline can undo customer_moves once contacts_access returns to edit');

select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_del_arch', 'ucw', 'Temp Archiver', 'apprentice', 'ucl', null, (select today from uct));
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, archived_at, archived_by) values
  ('uc_arch_del', 'ucw', 'Archived Contact', 'contact', 'ucl', 'ucl', now(), 'uc_del_arch');
delete from public.people where id = 'uc_del_arch';

select is(pg_temp.run_as(1, $$update public.people set notes = 'Post-delete edit' where id = 'uc_arch_del'$$),
  'rows=1', 'D-11b: editing archived contact after archiver deletion succeeds');
select is(pg_temp.q($$select (archived_at is not null)::text || ':' || coalesce(archived_by, 'NULL') from public.people where id = 'uc_arch_del'$$),
  'true:NULL', 'D-11b: people_guard preserves archived_by=NULL instead of misattributing to next editor');

-- ===========================================================================
-- SECTION 9: Iteration 3 Regressions (It2-1 through It2-5)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- It2-1: Fail-closed move & cancellation undo DELETE policies (unfiltered + transfer)
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.pipeline_moves set moved_at = now() - interval '2 hours' where id in ('uc-mv-bo1', 'uc-mv-bo2');
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_it2_c', 'ucw', 'It2 Downline Contact', 'contact', 'uca', 'uca'),
  ('uc_it2_d', 'ucw', 'It2 Deputy Contact',   'contact', 'uca', 'uca'),
  ('uc_it2_o', 'ucw', 'It2 Transfer Contact', 'contact', 'ucl', 'ucl');
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it2_c', 'first_meeting', 'uc-it2-pm1')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it2_o', 'first_meeting', 'uc-it2-pm2')$$);
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_it2_d', 'first_meeting', 'uc-it2-pm3')$$);
select pg_temp.run_as(1, $$select public.move_customer_card('uc_it2_o', 'first_meeting', 'uc-it2-cm2')$$);
select pg_temp.run_as(1, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by) values
  ('uc-it2-sc-c', 'ucw', 'customer',   'uc_it2_c', 'uca', 'first_meeting', 'no_show', 'ucl'),
  ('uc-it2-sc-r', 'ucw', 'recruiting', 'uc_it2_c', 'uca', 'first_meeting', 'no_show', 'ucl')$$);

-- Transfer uc_it2_o to Alex and downgrade Alex to view/view
select pg_temp.as_postgres();
update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it2_o';
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$);

-- 1..5: Filtered cancellation undo & transferred contact move undo blocked under view
select is(pg_temp.try_as(1, $$delete from public.pipeline_step_cancellations where id = 'uc-it2-sc-c'$$),
  'rows=0', 'It2-1: upline cannot undo customer step cancellation after contacts_access downgrades to view');
select is(pg_temp.try_as(1, $$delete from public.pipeline_step_cancellations where id = 'uc-it2-sc-r'$$),
  'rows=0', 'It2-1: upline cannot undo recruiting step cancellation after recruiting_access downgrades to view');
select is(pg_temp.q($$select count(*)::text from public.activity where id in ('stepcancel-uc-it2-sc-c', 'stepcancel-uc-it2-sc-r')$$),
  '2', 'It2-1: both stepcancel activity rows remain intact under view-only downgrade');
select is(pg_temp.try_as(1, $$delete from public.pipeline_moves where id = 'uc-it2-pm2'$$),
  'rows=0', 'It2-1: stale historical owner_id cannot undo pipeline_moves after transfer to view-only downline');
select is(pg_temp.try_as(1, $$delete from public.customer_moves where id = 'uc-it2-cm2'$$),
  'rows=0', 'It2-1: stale historical owner_id cannot undo customer_moves after transfer to view-only downline');

-- Downgrade Alex to private/private and attempt unfiltered DELETE across all 3 undo tables
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uca'$$);

-- 6..11: Unfiltered DELETE fails CLOSED for upline and deputy; moves, cards, cancellations & activity stay intact
select is(pg_temp.try_as(1, $$delete from public.pipeline_moves$$),
  'rows=0', 'It2-1: unfiltered DELETE FROM public.pipeline_moves fails closed under private privacy');
select is(pg_temp.try_as(1, $$delete from public.customer_moves$$),
  'rows=0', 'It2-1: unfiltered DELETE FROM public.customer_moves fails closed under private privacy');
select is(pg_temp.try_as(1, $$delete from public.pipeline_step_cancellations$$),
  'rows=0', 'It2-1: unfiltered DELETE FROM public.pipeline_step_cancellations fails closed under private privacy');
select is(pg_temp.try_as(4, $$delete from public.pipeline_moves$$),
  'rows=0', 'It2-1: deputy unfiltered DELETE FROM public.pipeline_moves fails closed under private privacy');
select is(
  pg_temp.q($$select count(*)::text from public.pipeline_moves where id in ('uc-it2-pm1', 'uc-it2-pm2', 'uc-it2-pm3')$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.customer_moves where id = 'uc-it2-cm2'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.pipeline_cards where person_id in ('uc_it2_c', 'uc_it2_d', 'uc_it2_o')$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.customer_cards where entry_id = 'uc_it2_o'$$),
  '3:1:3:1', 'It2-1: private moves and cards remain completely intact after unfiltered DELETE attempts');
select is(
  pg_temp.q($$select count(*)::text from public.pipeline_step_cancellations where id in ('uc-it2-sc-c', 'uc-it2-sc-r')$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.activity where id in ('stepcancel-uc-it2-sc-c', 'stepcancel-uc-it2-sc-r')$$),
  '2:2', 'It2-1: private cancellations and stepcancel activity rows remain intact after unfiltered DELETE');

-- ---------------------------------------------------------------------------
-- It2-2: Pure customer/contact recruiting write blocks & cross-track oracle closure
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$);

-- 12..18
select pg_temp.as_login(1);
select is(public.board_card_access('recruiting', 'uc_pure_k', true), false,
  'It2-2: board_card_access(recruiting, edit) is false on view-only pure customer');
select is(public.board_card_access('recruiting', 'uc_pure_c', true), false,
  'It2-2: board_card_access(recruiting, edit) is false on view-only pure contact');
select is(pg_temp.try_as(1, $$insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
  values ('uc-it2-tk', 'ucw', 'uc_pure_k', 'Injected task', 'ucl')$$),
  '42501', 'It2-2: upline cannot insert recruiting card_tasks onto view-only pure customer');
select is(pg_temp.try_as(1, $$insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
  values ('uc-it2-tc', 'ucw', 'uc_pure_c', 'Injected task', 'ucl')$$),
  '42501', 'It2-2: upline cannot insert recruiting card_tasks onto view-only pure contact');
select is(pg_temp.try_as(1, $$insert into public.card_notes (id, workspace_id, person_id, body)
  values ('uc-it2-nk', 'ucw', 'uc_pure_k', 'Injected note')$$),
  '42501', 'It2-2: upline cannot insert recruiting card_notes onto view-only pure customer');
select is(
  pg_temp.try_as(1, $$insert into public.pipeline_step_cancellations
    (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by)
    values ('uc-it2-inj', 'ucw', 'recruiting', 'uc_pure_k', 'uca', 'contact', 'no_show', 'ucl')$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.activity where id = 'stepcancel-uc-it2-inj'$$),
  '42501:0', 'It2-2: upline cannot inject recruiting cancellation or forged activity onto view-only pure customer');
select pg_temp.as_login(2);
select is(public.board_card_access('recruiting', 'uc_pure_k', true), true,
  'It2-2: owner Alex retains recruiting board_card_access on own pure customer (060 parity)');

-- 19..21: contacts_access=private, recruiting_access=edit closes cross-track existence oracle
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(public.board_card_access('recruiting', 'uc_pure_k', false), false,
  'It2-2: board_card_access(recruiting, read) is false on private pure customer (no existence oracle)');
select is(public.board_card_access('recruiting', 'uc_pure_k', true), false,
  'It2-2: board_card_access(recruiting, edit) is false on private pure customer');
select is(public.step_card_visible('recruiting', 'uc_pure_k'), false,
  'It2-2: step_card_visible(recruiting) is false on private pure customer');

-- ---------------------------------------------------------------------------
-- It2-3: Tier-1 pipeline_moves SELECT/undo under recruiting_access=private + multi-hop moves/sales
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);

-- 22..25: Upline Lena and Deputy Dee read AND undo their post-reg moves on Tier-1 uc_bo under recruiting_access=private
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_bo', 'uc-post-1', 'uc-mv-bo3')$$);
select pg_temp.as_login(1);
select is((select count(*)::int from public.pipeline_moves where id = 'uc-mv-bo3'), 1,
  'It2-3: upline Lena sees own post-reg Tier-1 move under sponsor recruiting_access=private');
select is(pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-mv-bo3'$$),
  'rows=1', 'It2-3: upline Lena undoes own post-reg Tier-1 move under sponsor recruiting_access=private');
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_bo', 'uc-post-1', 'uc-mv-bo4')$$);
select pg_temp.as_login(4);
select is((select count(*)::int from public.pipeline_moves where id = 'uc-mv-bo4'), 1,
  'It2-3: deputy Dee sees own post-reg Tier-1 move under sponsor recruiting_access=private');
select is(pg_temp.run_as(4, $$delete from public.pipeline_moves where id = 'uc-mv-bo4'$$),
  'rows=1', 'It2-3: deputy Dee undoes own post-reg Tier-1 move under sponsor recruiting_access=private');

-- 26..32: Multi-hop candidate-sponsored contact (uca -> uc_mh_cand -> uc_mh_dual) moves & sales
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.run_as(2, $$select public.move_customer_card('uc_mh_dual', 'first_meeting', 'uc-mh-cm1')$$);
select pg_temp.as_login(2);
select is((select count(*)::int from public.customer_moves where id = 'uc-mh-cm1'), 1,
  'It2-3: governing team owner Alex reads own multi-hop customer_moves row');
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.customer_moves where id = 'uc-mh-cm1') || ':' ||
  pg_temp.run_as(2, $$delete from public.customer_moves where id = 'uc-mh-cm1'$$),
  '1:rows=1', 'It2-3: upline Lena reads multi-hop customer_moves and Alex undoes own move');
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_mh_dual', 'first_meeting', 'uc-mh-pm1')$$);
select pg_temp.as_login(2);
select is((select count(*)::int from public.pipeline_moves where id = 'uc-mh-pm1'), 1,
  'It2-3: governing team owner Alex reads own multi-hop pipeline_moves row');
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.pipeline_moves where id = 'uc-mh-pm1') || ':' ||
  pg_temp.run_as(2, $$delete from public.pipeline_moves where id = 'uc-mh-pm1'$$),
  '1:rows=1', 'It2-3: upline Lena reads multi-hop pipeline_moves and Alex undoes own move');

select is(
  pg_temp.run_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv)
    values ('uc-s-mhd', 'ucw', 'uc_mh_dual', 'MultiHop Pack', date '2026-08-15', 120, 40) returning id$$) || ':' ||
  pg_temp.q($$select person_id from public.sales where id = 'uc-s-mhd'$$),
  'rows=1:uca', 'It2-3: multi-hop sales INSERT ... RETURNING succeeds and attributes person_id to governing team owner uca');
select pg_temp.as_login(2);
select is(
  (select count(*)::text from public.sales where id = 'uc-s-mhd') || ':' ||
  (select case when pg_temp.run_as(1, $$select id from public.sales where id = 'uc-s-mhd'$$) = 'rows=1' then '1' else '0' end),
  '1:1', 'It2-3: both governing team owner Alex and upline Lena read multi-hop sale under detailed');
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.sales where id = 'uc-s-mhd') || ':' ||
  (select total_pv::int::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-08'),
  '0:40', 'It2-3: multi-hop sale hidden in sales SELECT under totals_only/private but 40 PV attributed to uca in downline_monthly_sales_totals()');

-- ---------------------------------------------------------------------------
-- It2-4: Private-downline direct-RPC oracles & can_edit_contact 3-valued NULL fix
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_priv_p', 'ucw', 'Private Prospect', 'prospect', 'uca', 'uca');
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access) values
  ('ucb', 'ucw', 'view', 'edit')
  on conflict (person_id) do update set contacts_access = 'view', recruiting_access = 'edit';
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);

-- 33..41
select pg_temp.as_login(1);
select is(public.person_on_recruiting('uc_dual'), false,
  'It2-4: person_on_recruiting returns false under contacts_access=edit, recruiting_access=private');
select is(public.person_on_recruiting('uc_priv_p'), false,
  'It2-4: person_on_recruiting returns false for prospect under recruiting_access=private');
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(public.person_on_recruiting('uc_priv_p'), false,
  'It2-4: person_on_recruiting returns false when both tracks are private');
select is(public.contact_team_owner('uc_pure_k'), null,
  'It2-4: contact_team_owner returns NULL for private pure customer');
select is(public.contact_team_owner('uc_priv_p'), null,
  'It2-4: contact_team_owner returns NULL for both-private prospect');
select is(public.contact_team_owner('uca'), 'uca',
  'It2-4: contact_team_owner still resolves Tier-1 team member uca under private privacy');
select is(public.can_edit_contact('ucb', 'uc_priv_p'), false,
  'It2-4: can_edit_contact(spoofed_downline, private_prospect) returns false (no spoofed-owner oracle)');
select is(public.can_edit_contact('ucb', 'uc_pure_c')::text || ':' || (public.can_edit_contact('ucb', 'uc_pure_c') is not null)::text,
  'false:true', 'It2-4: can_edit_contact(view_downline, non_rec_contact) returns strict non-null false');
select is(public.can_edit_contact('ucb', 'uc_nonexistent')::text || ':' || (public.can_edit_contact('ucb', 'uc_nonexistent') is not null)::text,
  'false:true', 'It2-4: can_edit_contact(view_downline, nonexistent) returns strict non-null false');

-- ---------------------------------------------------------------------------
-- It2-5: 3-hop chain with stale intermediate upline_privacy consistency
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_3h_dem', 'ucw', 'Demoted Intermediate', 'prospect', 'uca',       'uca'),
  ('uc_3h_c2',  'ucw', 'Mid Contact',          'contact',  'uc_3h_dem', 'uc_3h_dem'),
  ('uc_3h_c3',  'ucw', 'Leaf Customer',        'customer', 'uc_3h_c2',  'uc_3h_c2');
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access) values
  ('uc_3h_dem', 'ucw', 'view', 'view');

-- 42..47
select pg_temp.as_login(1);
select is(public.board_card_access('customer', 'uc_3h_c3', true), false,
  'It2-5: 3-hop stale intermediate contacts_access=view blocks board_card_access(customer, edit)');
select is(public.can_edit_contact('uc_3h_c2', 'uc_3h_c3', 'customer'), false,
  'It2-5: 3-hop stale intermediate contacts_access=view blocks can_edit_contact');
select is(pg_temp.try_as(1, $$select public.move_customer_card('uc_3h_c3', 'first_meeting')$$),
  '42501', 'It2-5: 3-hop stale intermediate contacts_access=view blocks move_customer_card with 42501');
select is(pg_temp.try_as(1, $$select public.move_pipeline_card('uc_3h_c3', 'contact')$$),
  '42501', 'It2-5: 3-hop stale intermediate recruiting_access=view blocks move_pipeline_card with 42501');
select is(pg_temp.try_as(1, format($$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv)
  values ('uc-s-3h', 'ucw', 'uc_3h_c3', 'Blocked Pack', %L::date, 50, 10)$$, (select today from uct))),
  '42501', 'It2-5: 3-hop stale intermediate contacts_access=view blocks sales INSERT with 42501');

select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uc_3h_dem';
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.visible_person_ids() v(id) where v.id = 'uc_3h_c3') || ':' ||
  public.board_card_access('customer', 'uc_3h_c3', false)::text || ':' ||
  coalesce(public.contact_team_owner('uc_3h_c3'), 'NULL') || ':' ||
  public.can_edit_contact('uc_3h_c2', 'uc_3h_c3', 'customer')::text,
  '0:false:NULL:false', 'It2-5: 3-hop stale intermediate private privacy agrees 100% across visible_person_ids, board_card_access, contact_team_owner, and can_edit_contact');

-- ===========================================================================
-- SECTION 10: Iteration 4 Hardening Regressions (It3-C2-1, It3-C1-1, It3-C1-2, It3-C1-3)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- It3-C2-1: board_card_access & sales_customer_access NULL args fail strictly closed
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'totals_only', recruiting_access = 'private' where person_id = 'uca'$$);

-- 1..5
select pg_temp.as_login(1);
select is(
  public.board_card_access('recruiting', 'uc_priv_p', null)::text || ':' ||
  (public.board_card_access('recruiting', 'uc_priv_p', null) is not null)::text,
  'false:true', 'It3-C2-1: board_card_access(recruiting, private_prospect, NULL) returns strict non-null false');
select is(
  public.board_card_access('customer', 'uc_pure_k', null)::text || ':' ||
  (public.board_card_access('customer', 'uc_pure_k', null) is not null)::text,
  'false:true', 'It3-C2-1: board_card_access(customer, private_customer, NULL) returns strict non-null false');
select pg_temp.as_login(4);
select is(
  public.board_card_access('recruiting', 'uc_priv_p', null)::text || ':' ||
  public.board_card_access('customer', 'uc_pure_k', null)::text || ':' ||
  public.board_card_access('customer', 'uc_3h_c3', null)::text,
  'false:false:false', 'It3-C2-1: deputy Dee gets false on NULL p_require_edit across 1-hop and 3-hop private cards');
select pg_temp.as_login(1);
select is(
  public.sales_customer_access('uc_pure_k', null)::text || ':' ||
  (public.sales_customer_access('uc_pure_k', null) is not null)::text || ':' ||
  public.sales_customer_access(null, false)::text || ':' ||
  public.sales_customer_access('uc_pure_k', false)::text || ':' ||
  public.sales_customer_access('uc_nonexistent', false)::text,
  'false:true:false:false:false', 'It3-C2-1: sales_customer_access fails strictly closed to non-null false on NULL args and private contacts');
select pg_temp.as_postgres();
select is(
  has_function_privilege('anon', 'public.sales_customer_access(text, boolean)', 'execute')::text || ':' ||
  (select count(*)::text from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
     cross join lateral aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
    where n.nspname = 'public' and p.proname = 'sales_customer_access' and a.grantee = 0) || ':' ||
  has_function_privilege('authenticated', 'public.sales_customer_access(text, boolean)', 'execute')::text,
  'false:0:true', 'It3-C2-1: sales_customer_access execute privileges locked down (anon=f, PUBLIC=0, authenticated=t)');

-- ---------------------------------------------------------------------------
-- It3-C1-1: visible_person_ids() does not prune non-recruiting intermediates
--           under contacts_access='private', recruiting_access='edit' (2-hop & 3-hop)
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uc_3h_dem';
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_it4_mid',  'ucw', 'It4 Mid Customer',  'customer', 'uca',        'uca'),
  ('uc_it4_leaf', 'ucw', 'It4 Leaf Prospect', 'prospect', 'uc_it4_mid', 'uc_it4_mid');
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it4_leaf', 'first_meeting', 'uc-it4-pm1')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_3h_c3', 'first_meeting', 'uc-it4-pm3')$$);

-- 2-hop test: Alex sets contacts_access='private', recruiting_access='edit'
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);

-- 6..9
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.visible_person_ids() v(id) where v.id = 'uc_it4_mid') || ':' ||
  (select count(*)::text from public.people where id = 'uc_it4_mid') || ':' ||
  public.board_card_access('customer', 'uc_it4_mid', false)::text || ':' ||
  public.board_card_access('recruiting', 'uc_it4_mid', false)::text || ':' ||
  coalesce(public.contact_team_owner('uc_it4_mid'), 'NULL'),
  '0:0:false:false:NULL', 'It3-C1-1 (2-hop): non-recruiting intermediate uc_it4_mid stays completely hidden under contacts=private, recruiting=edit');
select is(
  (select count(*)::text from public.visible_person_ids() v(id) where v.id = 'uc_it4_leaf') || ':' ||
  (select count(*)::text from public.people where id = 'uc_it4_leaf') || ':' ||
  (select count(*)::text from public.pipeline_cards where person_id = 'uc_it4_leaf') || ':' ||
  (select count(*)::text from public.pipeline_moves where id = 'uc-it4-pm1') || ':' ||
  public.board_card_access('recruiting', 'uc_it4_leaf', true)::text || ':' ||
  public.person_on_recruiting('uc_it4_leaf')::text || ':' ||
  coalesce(public.contact_team_owner('uc_it4_leaf'), 'NULL'),
  '1:1:1:1:true:true:uca', 'It3-C1-1 (2-hop): recruiting leaf uc_it4_leaf has 100% parity across visible_person_ids, people, pipeline_cards, pipeline_moves, and helpers');
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it4_leaf', 'first_plan', 'uc-it4-pm2')$$) || ':' ||
  public.board_card_access('customer', 'uc_it4_leaf', false)::text,
  'rows=1:false', 'It3-C1-1 (2-hop): upline Lena moves uc_it4_leaf on recruiting while customer board stays hidden');
select pg_temp.as_connector(1, 1);
select is(
  pg_temp.ids_from(public.agent_list_prospects(50, 'It4 Leaf'), 'prospects', array['id']) || ':' ||
  pg_temp.ids_from(public.agent_list_prospects(50, 'It4 Mid'), 'prospects', array['id']),
  'uc_it4_leaf:', 'It3-C1-1 (2-hop): agent_list_prospects returns uc_it4_leaf while hiding uc_it4_mid');

-- 3-hop test: Alex open, uc_3h_dem sets contacts_access='private', recruiting_access='edit'
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uc_3h_dem';

-- 10..12
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.visible_person_ids() v(id) where v.id = 'uc_3h_c2') || ':' ||
  (select count(*)::text from public.people where id = 'uc_3h_c2') || ':' ||
  public.board_card_access('recruiting', 'uc_3h_c2', false)::text,
  '0:0:false', 'It3-C1-1 (3-hop): non-recruiting intermediate uc_3h_c2 stays hidden under dem contacts=private, recruiting=edit');
select is(
  (select count(*)::text from public.visible_person_ids() v(id) where v.id = 'uc_3h_c3') || ':' ||
  (select count(*)::text from public.people where id = 'uc_3h_c3') || ':' ||
  (select count(*)::text from public.pipeline_cards where person_id = 'uc_3h_c3') || ':' ||
  (select count(*)::text from public.pipeline_moves where id = 'uc-it4-pm3') || ':' ||
  public.board_card_access('recruiting', 'uc_3h_c3', true)::text || ':' ||
  public.board_card_access('customer', 'uc_3h_c3', false)::text,
  '1:1:1:1:true:false', 'It3-C1-1 (3-hop): dual-board leaf uc_3h_c3 has 100% recruiting parity while customer board stays hidden');
-- 12..13
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_3h_c3', 'first_plan', 'uc-it4-pm4')$$),
  'rows=1', 'It3-C1-1 (3-hop): upline Lena moves dual-board leaf uc_3h_c3 on recruiting');
select pg_temp.as_connector(1, 1);
select is(
  pg_temp.ids_from(public.agent_list_prospects(50, 'Leaf Customer'), 'prospects', array['id']),
  'uc_3h_c3', 'It3-C1-1 (3-hop): agent_list_prospects returns dual-board leaf uc_3h_c3');

-- ---------------------------------------------------------------------------
-- It3-C1-2: Pre-existing / service-inserted candidate-attributed sales rows
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit' where person_id in ('uca', 'uc_3h_dem');
insert into public.sales (id, workspace_id, person_id, customer_id, product, date, amount, pv)
  values ('uc-it4-scand', 'ucw', 'uc_mh_cand', 'uc_mh_dual', 'Legacy Cand Pack', date '2026-06-15', 90, 30);

-- 14..19
select pg_temp.as_login(2);
select is((select count(*)::int from public.sales where id = 'uc-it4-scand'), 1,
  'It3-C1-2: governing owner Alex reads candidate-attributed sale under open privacy');
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.sales where id = 'uc-it4-scand') || ':' ||
  (select total_pv::int::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-06'),
  '1:30', 'It3-C1-2: upline Lena reads candidate-attributed sale matching downline_monthly_sales_totals()');
select pg_temp.as_login(4);
select is((select count(*)::int from public.sales where id = 'uc-it4-scand'), 1,
  'It3-C1-2: deputy Dee reads candidate-attributed sale under open privacy');
select is(
  pg_temp.try_as(2, $$update public.sales set pv = 35 where id = 'uc-it4-scand'$$) || ':' ||
  pg_temp.try_as(2, $$delete from public.sales where id = 'uc-it4-scand'$$) || ':' ||
  pg_temp.try_as(1, $$update public.sales set pv = 35 where id = 'uc-it4-scand'$$) || ':' ||
  pg_temp.try_as(1, $$delete from public.sales where id = 'uc-it4-scand'$$),
  'rows=1:rows=1:rows=1:rows=1', 'It3-C1-2: both Alex and Lena can UPDATE and DELETE candidate-attributed sale under open privacy');
select pg_temp.as_login(6);
select is((select count(*)::int from public.sales where id = 'uc-it4-scand'), 0,
  'It3-C1-2: candidate Cal still sees 0 rows for candidate-attributed sale');
select pg_temp.as_login(5);
select is((select count(*)::int from public.sales where id = 'uc-it4-scand'), 0,
  'It3-C1-2: crossline Xavier still sees 0 rows for candidate-attributed sale');

-- 20..21: sales_access = 'totals_only' on Alex
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select pg_temp.as_login(2);
select is(
  (select count(*)::text from public.sales where id = 'uc-it4-scand') || ':' ||
  pg_temp.try_as(2, $$update public.sales set pv = 35 where id = 'uc-it4-scand'$$) || ':' ||
  pg_temp.try_as(2, $$delete from public.sales where id = 'uc-it4-scand'$$),
  '1:rows=1:rows=1', 'It3-C1-2: under totals_only Alex still SELECTs, UPDATEs, and DELETEs candidate-attributed sale');
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.sales where id = 'uc-it4-scand') || ':' ||
  (select total_pv::int::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-06') || ':' ||
  pg_temp.try_as(1, $$update public.sales set pv = 35 where id = 'uc-it4-scand'$$) || ':' ||
  pg_temp.try_as(1, $$delete from public.sales where id = 'uc-it4-scand'$$),
  '0:30:rows=0:rows=0', 'It3-C1-2: under totals_only Lena sees 0 and cannot UPDATE/DELETE while downline_monthly_sales_totals() stays 30 PV');

-- 22..23: contacts_access = 'private', sales_access = 'detailed' on Alex
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.as_login(2);
select is(
  (select count(*)::text from public.sales where id = 'uc-it4-scand') || ':' ||
  pg_temp.try_as(2, $$update public.sales set pv = 35 where id = 'uc-it4-scand'$$),
  '1:rows=1', 'It3-C1-2: under contacts_access=private Alex still manages candidate-attributed sale');
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.sales where id = 'uc-it4-scand') || ':' ||
  (select total_pv::int::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-06') || ':' ||
  pg_temp.try_as(1, $$update public.sales set pv = 35 where id = 'uc-it4-scand'$$),
  '0:30:rows=0', 'It3-C1-2: under contacts_access=private Lena sees 0 while downline_monthly_sales_totals() stays 30 PV');

-- ---------------------------------------------------------------------------
-- It3-C1-3: 2-hop vs 3-hop sales_access='totals_only' consistency & owner self-access
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'edit', sales_access = 'totals_only', recruiting_access = 'edit' where person_id = 'uc_3h_dem';
insert into public.sales (id, workspace_id, person_id, customer_id, product, date, amount, pv) values
  ('uc-it4-s2h', 'ucw', 'uca', 'uc_3h_c2', 'TwoHop Pack',   date '2026-05-10', 45, 15),
  ('uc-it4-s3h', 'ucw', 'uca', 'uc_3h_c3', 'ThreeHop Pack', date '2026-05-12', 60, 20);

-- 24..28
select pg_temp.as_login(1);
select is(
  public.sales_can_write_customer('uc_3h_c2')::text || ':' ||
  public.sales_can_write_customer('uc_3h_c3')::text,
  'false:false', 'It3-C1-3: upline Lena gets sales_can_write_customer=false on BOTH 2-hop and 3-hop under intermediate totals_only');
select pg_temp.as_login(2);
select is(
  public.sales_can_write_customer('uc_3h_c2')::text || ':' ||
  public.sales_can_write_customer('uc_3h_c3')::text,
  'false:false', 'It3-C1-3: governing owner Alex gets sales_can_write_customer=false on BOTH 2-hop and 3-hop under intermediate totals_only');
select is(
  pg_temp.try_as(1, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv) values ('uc-it4-i1', 'ucw', 'uc_3h_c2', 'Blocked', date '2026-05-15', 10, 5)$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv) values ('uc-it4-i2', 'ucw', 'uc_3h_c3', 'Blocked', date '2026-05-15', 10, 5)$$) || ':' ||
  pg_temp.try_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv) values ('uc-it4-i3', 'ucw', 'uc_3h_c2', 'Blocked', date '2026-05-15', 10, 5)$$) || ':' ||
  pg_temp.try_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv) values ('uc-it4-i4', 'ucw', 'uc_3h_c3', 'Blocked', date '2026-05-15', 10, 5)$$),
  '42501:42501:42501:42501', 'It3-C1-3: INSERT INTO public.sales fails 42501 for both Lena and Alex on both 2-hop and 3-hop');
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.sales where id in ('uc-it4-s2h', 'uc-it4-s3h')) || ':' ||
  (select total_pv::int::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-05'),
  '0:35', 'It3-C1-3: upline Lena sees 0 granular sales for both 2-hop and 3-hop while downline_monthly_sales_totals() preserves 35 PV');
select pg_temp.as_login(2);
select is((select count(*)::int from public.sales where id in ('uc-it4-s2h', 'uc-it4-s3h')), 0,
  'It3-C1-3: governing owner Alex sees 0 granular sales for both 2-hop and 3-hop under intermediate totals_only');

-- 29..31: Owner self-totals_only (Alex retains full SELECT/INSERT/UPDATE/DELETE; upline/deputy blocked)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'totals_only', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_login(2);
select is(
  public.sales_can_write_customer('uc_k1')::text || ':' ||
  public.sales_can_write_customer('uc_mh_dual')::text || ':' ||
  (select count(*)::text from public.sales where id = 'uc-s-mhd') || ':' ||
  pg_temp.try_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv) values ('uc-it4-self', 'ucw', 'uc_mh_dual', 'Self Pack', date '2026-04-10', 30, 10)$$) || ':' ||
  pg_temp.try_as(2, $$update public.sales set pv = 45 where id = 'uc-s-mhd'$$) || ':' ||
  pg_temp.try_as(2, $$delete from public.sales where id = 'uc-s-mhd'$$),
  'true:true:1:rows=1:rows=1:rows=1', 'It3-C1-3: owner Alex retains full SELECT/INSERT/UPDATE/DELETE on own 1-hop and multi-hop customers under self totals_only');
select pg_temp.as_login(1);
select is(
  public.sales_can_write_customer('uc_k1')::text || ':' ||
  public.sales_can_write_customer('uc_mh_dual')::text || ':' ||
  (select count(*)::text from public.sales where id = 'uc-s-mhd'),
  'false:false:0', 'It3-C1-3: upline Lena is blocked from reading/writing sales under Alex totals_only');
select pg_temp.as_login(4);
select is(
  public.sales_can_write_customer('uc_mh_dual')::text || ':' ||
  (select count(*)::text from public.sales where id = 'uc-s-mhd'),
  'false:0', 'It3-C1-3: deputy Dee is blocked from reading/writing sales under Alex totals_only');

-- 32..35: Direct-RPC oracle checks on sales_customer_access across candidate, crossline, downline, cross-workspace
select pg_temp.as_login(6);
select is(public.sales_customer_access('uc_k1', false), false,
  'It3-C1-3: candidate Cal gets false from sales_customer_access');
select pg_temp.as_login(5);
select is(public.sales_customer_access('uc_k1', false), false,
  'It3-C1-3: crossline Xavier gets false from sales_customer_access');
select pg_temp.as_login(3);
select is(public.sales_customer_access('uc_k1', false), false,
  'It3-C1-3: downline Bea gets false from sales_customer_access');
select pg_temp.as_login(1);
select is(public.sales_customer_access('ucz1', false), false,
  'It3-C1-3: cross-workspace target returns false from sales_customer_access');

-- ===========================================================================
-- SECTION 11: Iteration 5 Hardening Regressions (It4-R2-1/C2-1, It4-C1-1/C2-2, It4-C2-3)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 11A. It4-R2-1 / It4-C2-1: Unfiltered UPDATE/DELETE on public.sales & zero PV theft
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem');
insert into public.upline_privacy (person_id, workspace_id, contacts_access, sales_access, recruiting_access)
values ('ucc', 'ucw', 'edit', 'totals_only', 'edit')
on conflict (person_id) do update
  set contacts_access = 'edit', sales_access = 'totals_only', recruiting_access = 'edit';

insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_it5_xfr', 'ucw', 'It5 Transfer Cust', 'customer', 'uca', 'uca'),
  ('uc_it5_xk',  'ucw', 'It5 Crossline Cust', 'customer', 'ucx', 'ucx'),
  ('uc_it5_lk',  'ucw', 'It5 Lena Cust',      'customer', 'ucl', 'ucl');

insert into public.sales (id, workspace_id, person_id, customer_id, product, date, amount, pv) values
  ('uc-it5-s-prereg', 'ucw', 'uca', 'ucb',        'PreReg Pack',  date '2026-02-05', 120, 40),
  ('uc-it5-s-xfr',    'ucw', 'uca', 'uc_it5_xfr', 'Xfer Pack',    date '2026-02-08', 450, 150),
  ('uc-it5-s-cal',    'ucw', 'ucc', 'uc_it5_lk',  'Cand Pack',    date '2026-02-10', 75,  25),
  ('uc-it5-s-xown',   'ucw', 'ucx', 'uc_it5_xk',  'XOwn Pack',    date '2026-02-12', 240, 80);

-- Transfer uc_it5_xfr from Alex to crossline Xavier (normal Contact transfer)
update public.people set owner_id = 'ucx', sponsor_id = 'ucx' where id = 'uc_it5_xfr';

-- 1: Downline Bea (former customer, now ibo) running unfiltered UPDATE/DELETE cannot touch Alex's pre-reg sale
select pg_temp.as_login(3);
select pg_temp.run_as(3, $$update public.sales set pv = 0$$);
select pg_temp.run_as(3, $$update public.sales set person_id = null$$);
select pg_temp.run_as(3, $$delete from public.sales$$);
select pg_temp.as_login(3);
select is(
  (select count(*)::text from public.sales where id = 'uc-it5-s-prereg') || ':' ||
  pg_temp.q($$select person_id || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it5-s-prereg'$$),
  '0:uca:40.00', 'It4-R2-1/C2-1: downline Bea unfiltered UPDATE/DELETE leaves upline Alex pre-reg sale untouched');

-- 2: Crossline Xavier running unfiltered UPDATE pv=0 / person_id=null steals ZERO PV from Alex's pre-transfer sale
select pg_temp.as_login(5);
select pg_temp.run_as(5, $$update public.sales set pv = 0$$);
select pg_temp.run_as(5, $$update public.sales set person_id = null$$);
select pg_temp.as_postgres();
update public.sales set pv = 80 where id = 'uc-it5-s-xown';
select pg_temp.as_login(5);
select is(
  (select count(*)::text from public.sales where id = 'uc-it5-s-xfr') || ':' ||
  pg_temp.q($$select person_id || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it5-s-xfr'$$) || ':' ||
  (select coalesce(sum(total_pv), 0)::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'ucx' and month = '2026-02'),
  '0:uca:150.00:80.00', 'It4-C2-1: crossline Xavier unfiltered UPDATE pv=0 / person_id=null steals zero PV from Alex');

-- 3: Crossline Xavier unfiltered DELETE wipes only Xavier's own sales, leaving Alex's pre-transfer sale intact
select pg_temp.run_as(5, $$delete from public.sales$$);
select is(
  pg_temp.q($$select count(*)::text from public.sales where id = 'uc-it5-s-xown'$$) || ':' ||
  pg_temp.q($$select count(*)::text || ':' || person_id || ':' || pv::numeric(10,2)::text
                from public.sales where id = 'uc-it5-s-xfr' group by person_id, pv$$),
  '0:1:uca:150.00', 'It4-R2-1/C2-1: crossline Xavier unfiltered DELETE leaves Alex pre-transfer sale intact');

-- 4: Crossline Xavier can still legitimately INSERT/UPDATE/DELETE a new sale on transferred customer uc_it5_xfr
select is(
  pg_temp.run_as(5, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv)
    values ('uc-it5-s-xnew', 'ucw', 'uc_it5_xfr', 'New Xfer Sale', date '2026-02-14', 90, 30)$$) || ':' ||
  pg_temp.q($$select person_id from public.sales where id = 'uc-it5-s-xnew'$$) || ':' ||
  pg_temp.try_as(5, $$update public.sales set pv = 35 where id = 'uc-it5-s-xnew'$$) || ':' ||
  pg_temp.run_as(5, $$delete from public.sales where id = 'uc-it5-s-xnew'$$),
  'rows=1:ucx:rows=1:rows=1', 'It4-C2-1: crossline Xavier still logs, edits, and deletes own new sales on transferred customer');

-- 5..7: Transfer uc_it5_xfr to Lena; Alex sets totals_only; Lena & Dee unfiltered UPDATE/DELETE must leave Alex's & Cal's sales intact
select pg_temp.as_postgres();
update public.people set owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it5_xfr';
select pg_temp.run_as(2, $$update public.upline_privacy set sales_access = 'totals_only' where person_id = 'uca'$$);

select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.sales where id in ('uc-it5-s-prereg', 'uc-it5-s-xfr', 'uc-it5-s-cal')) || ':' ||
  (select total_pv::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-02'),
  '0:190.00', 'It4-R2-1: under totals_only Lena sees 0 granular rows while Alex 2026-02 totals equal 190.00 PV');

select pg_temp.run_as(1, $$update public.sales set pv = 0$$);
select pg_temp.run_as(1, $$update public.sales set person_id = null$$);
select pg_temp.run_as(1, $$delete from public.sales$$);
select pg_temp.as_login(1);
select is(
  pg_temp.q($$select person_id || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it5-s-prereg'$$) || '|' ||
  pg_temp.q($$select person_id || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it5-s-xfr'$$) || '|' ||
  pg_temp.q($$select person_id || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it5-s-cal'$$) || '|' ||
  (select total_pv::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-02'),
  'uca:40.00|uca:150.00|ucc:25.00|190.00',
  'It4-R2-1/C2-1: upline Lena unfiltered UPDATE/DELETE leaves totals_only pre-reg, transferred, and Contact-attributed sales 100% intact');

select pg_temp.run_as(4, $$update public.sales set pv = 0$$);
select pg_temp.run_as(4, $$update public.sales set person_id = null$$);
select pg_temp.run_as(4, $$delete from public.sales$$);
select pg_temp.as_login(4);
select is(
  pg_temp.q($$select person_id || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it5-s-prereg'$$) || '|' ||
  pg_temp.q($$select person_id || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it5-s-xfr'$$) || '|' ||
  pg_temp.q($$select person_id || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it5-s-cal'$$) || '|' ||
  (select total_pv::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-02'),
  'uca:40.00|uca:150.00|ucc:25.00|190.00',
  'It4-R2-1/C2-1: deputy Dee unfiltered UPDATE/DELETE leaves totals_only pre-reg, transferred, and Contact-attributed sales 100% intact');

-- 8: Owner Alex under self totals_only retains full INSERT/SELECT/UPDATE/DELETE on own sales
select pg_temp.as_login(2);
select is(
  (select count(*)::text from public.sales where id = 'uc-it5-s-prereg') || ':' ||
  pg_temp.try_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv)
    values ('uc-it5-s-aown', 'ucw', 'uc_k1', 'Alex Self', date '2026-02-18', 60, 20)$$) || ':' ||
  pg_temp.try_as(2, $$update public.sales set pv = 45 where id = 'uc-it5-s-prereg'$$) || ':' ||
  pg_temp.try_as(2, $$delete from public.sales where id = 'uc-it5-s-prereg'$$),
  '1:rows=1:rows=1:rows=1', 'It4-R2-1: owner Alex under self totals_only retains full SELECT/INSERT/UPDATE/DELETE');

-- 9: Under open privacy, Lena & Dee retain full INSERT/UPDATE/DELETE, and person_id IS NULL falls through cleanly
select pg_temp.run_as(2, $$update public.upline_privacy set sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.as_postgres();
insert into public.sales (id, workspace_id, person_id, customer_id, product, date, amount, pv)
values ('uc-it5-s-null', 'ucw', null, 'uc_k1', 'Orphan Seller Pack', date '2026-02-20', 30, 10);
-- Bypass sales_attribute for null-seller setup check (force person_id = null as if seller deleted ON DELETE SET NULL)
alter table public.sales disable trigger sales_attribute;
update public.sales set person_id = null where id = 'uc-it5-s-null';
alter table public.sales enable trigger sales_attribute;
select is(
  pg_temp.try_as(1, $$insert into public.sales (id, workspace_id, customer_id, product, date, amount, pv)
    values ('uc-it5-s-lopen', 'ucw', 'uc_k1', 'Lena Open', date '2026-02-21', 30, 10)$$) || ':' ||
  pg_temp.try_as(1, $$update public.sales set pv = 42 where id = 'uc-it5-s-prereg'$$) || ':' ||
  pg_temp.try_as(4, $$delete from public.sales where id = 'uc-it5-s-prereg'$$) || ':' ||
  pg_temp.try_as(1, $$update public.sales set pv = 12 where id = 'uc-it5-s-null'$$) || ':' ||
  pg_temp.try_as(1, $$delete from public.sales where id = 'uc-it5-s-null'$$),
  'rows=1:rows=1:rows=1:rows=1:rows=1',
  'It4-R2-1: open upline Lena & deputy Dee retain full INSERT/UPDATE/DELETE and person_id IS NULL falls through cleanly');

-- ---------------------------------------------------------------------------
-- 11B. It4-C1-1 / It4-C2-2: UPDATE public.people & agent_update_prospect on
--      2-hop & 3-hop It3-C1-1 chains (hidden intermediate under contacts=private, recruiting=edit)
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uc_3h_dem';

-- 10: 2-hop Lena UPDATE notes & rating succeed on uc_it4_leaf despite hidden intermediate, while archived_at fails 42501 under contacts=private (It7-D7)
select is(
  pg_temp.run_as(1, $$update public.people set notes = 'it5 lena 2h' where id = 'uc_it4_leaf'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set rating = 'hot' where id = 'uc_it4_leaf'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_it4_leaf'$$),
  'rows=1:rows=1:42501',
  'It4-C1-1/C2-2 + It7-D7 (2-hop): upline Lena edits notes & rating on uc_it4_leaf despite hidden intermediate, while archive fails 42501 under contacts=private');

-- 11: 2-hop Lena agent_update_prospect succeeds without 42501 crash
select pg_temp.as_connector(1, 1);
select is(
  (public.agent_update_prospect('uc_it4_leaf', '{"notes":"it5 agent 2h"}'::jsonb) ->> 'notes'),
  'it5 agent 2h',
  'It4-C1-1/C2-2 (2-hop): agent_update_prospect succeeds for upline Lena on uc_it4_leaf');

-- 12: 2-hop Deputy Dee UPDATE notes succeeds while archive fails 42501 under contacts=private (It7-D7)
select is(
  pg_temp.run_as(4, $$update public.people set notes = 'it5 dee 2h' where id = 'uc_it4_leaf'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set archived_at = now() where id = 'uc_it4_leaf'$$),
  'rows=1:42501',
  'It4-C1-1/C2-2 + It7-D7 (2-hop): deputy Dee edits notes on uc_it4_leaf despite hidden intermediate, while archive fails 42501 under contacts=private');

-- 13..17: 3-hop (Alex open, uc_3h_dem contacts=private, recruiting=edit -> hidden uc_3h_c2 -> dual uc_3h_c3)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uc_3h_dem';

select is(
  pg_temp.run_as(1, $$update public.people set notes = 'it5 lena 3h' where id = 'uc_3h_c3'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set rating = 'warm' where id = 'uc_3h_c3'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_3h_c3'$$),
  'rows=1:rows=1:42501',
  'It4-C1-1/C2-2 + It7-D7 (3-hop): upline Lena edits notes & rating on uc_3h_c3 despite hidden intermediate, while archive fails 42501 under contacts=private');

select pg_temp.as_connector(1, 1);
select is(
  (public.agent_update_prospect('uc_3h_c3', '{"notes":"it5 agent 3h"}'::jsonb) ->> 'notes'),
  'it5 agent 3h',
  'It4-C1-1/C2-2 (3-hop): agent_update_prospect succeeds for upline Lena on uc_3h_c3');

select is(
  pg_temp.run_as(4, $$update public.people set notes = 'it5 dee 3h' where id = 'uc_3h_c3'$$),
  'rows=1',
  'It4-C1-1/C2-2 (3-hop): deputy Dee edits notes on uc_3h_c3 despite hidden intermediate uc_3h_c2');

select is(
  pg_temp.run_as(2, $$update public.people set notes = 'it5 alex 3h' where id = 'uc_3h_c3'$$),
  'rows=1',
  'It4-C1-1/C2-2 (3-hop): governing owner Alex edits notes on uc_3h_c3 despite hidden intermediate uc_3h_c2');

select pg_temp.as_connector(2, 2);
select is(
  (public.agent_update_prospect('uc_3h_c3', '{"notes":"it5 alex agent 3h"}'::jsonb) ->> 'notes'),
  'it5 alex agent 3h',
  'It4-C1-1/C2-2 (3-hop): agent_update_prospect succeeds for governing owner Alex on uc_3h_c3');

-- 18..19: Negative reparenting invariants MUST still fail closed (hidden Contact, crossline, cross-workspace, null, view-only, visible Contact)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uc_it4_mid' where id = 'uc_p1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucx' where id = 'uc_p1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucz1' where id = 'uc_p1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = null, sponsor_id = null where id = 'uc_p1'$$),
  '42501:42501:42501:42501',
  'It4-C1-1/C2-2: illegal reparenting onto hidden Contact, crossline, cross-workspace, or null owner fails 42501');

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca' where id = 'uc_it5_lk'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uc_it4_mid' where id = 'uc_p1'$$),
  '42501:rows=1:23514',
  'It4-C1-1/C2-2: illegal reparenting onto view-only downline (42501) and visible Contact (23514) fails closed');

-- ---------------------------------------------------------------------------
-- 11C. It4-C2-3: 2-hop & 3-hop registration sponsor promotion, undo, and people_guard
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
create function pg_temp.reg_vis(p_login int, p_id text, p_move_id text) returns text language plpgsql as $$
declare
  v_out text;
begin
  perform pg_temp.as_login(p_login);
  select (p_id in (select public.visible_team_ids()))::text || ':' ||
         (p_id in (select public.visible_person_ids()))::text || ':' ||
         (select count(*)::text from public.people where id = p_id) || ':' ||
         (select count(*)::text from public.pipeline_cards where person_id = p_id) || ':' ||
         (select count(*)::text from public.pipeline_moves where id = p_move_id) || ':' ||
         public.board_card_access('recruiting', p_id, true)::text
    into v_out;
  return v_out;
end $$;

update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'uc_3h_dem');

insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_it5_r2m',    'ucw', 'It5 Reg2 Mid',       'contact',  'uca',        'uca'),
  ('uc_it5_r2p',    'ucw', 'It5 Reg2 Prosp A',   'prospect', 'uc_it5_r2m', 'uc_it5_r2m'),
  ('uc_it5_r2p2',   'ucw', 'It5 Reg2 Prosp L',   'prospect', 'uc_it5_r2m', 'uc_it5_r2m'),
  ('uc_it5_r3p',    'ucw', 'It5 Reg3 Prosp L',   'prospect', 'uc_3h_c2',   'uc_3h_c2'),
  ('uc_it5_direct', 'ucw', 'It5 Direct Promote', 'prospect', 'uc_it5_r2m', 'uc_it5_r2m');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it5_r2p',  'ucw', 'first_plan'),
  ('uc_it5_r2p2', 'ucw', 'first_plan'),
  ('uc_it5_r3p',  'ucw', 'first_plan');

-- 20..21: people_guard() blocks direct UPDATE promotion leaving a Contact sponsor_id (visible 23514, hidden 42501),
--         while explicit Tier-1 sponsor_id = 'uca' succeeds and enters visible_team_ids()
select is(
  pg_temp.try_as(2, $$update public.people set biz_class = 'apprentice', owner_id = null where id = 'uc_it5_direct'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null where id = 'uc_it5_direct'$$),
  '23514:rows=1:42501',
  'It4-C2-3: people_guard blocks direct Contact-sponsored promotion (23514 visible, 42501 hidden)');

select pg_temp.run_as(2, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it5_direct'$$);
select is(
  pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
                from public.people where id = 'uc_it5_direct'$$) || '|' ||
  pg_temp.reg_vis(2, 'uc_it5_direct', 'uc-it5-none') || '|' ||
  pg_temp.reg_vis(1, 'uc_it5_direct', 'uc-it5-none'),
  'apprentice:NULL:uca|true:true:1:0:0:true|true:true:1:0:0:true',
  'It4-C2-3: direct promotion with explicit Tier-1 sponsor_id=uca succeeds and enters visible_team_ids() for Alex and Lena');

-- 22..25: 2-hop registration + post-reg visibility + undo + post-undo visibility as governing owner Alex
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(2, $$select public.move_pipeline_card('uc_it5_r2p', 'registered', 'uc-it5-reg2a')$$) || ':' ||
  pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
                from public.people where id = 'uc_it5_r2p'$$) || ':' ||
  pg_temp.q($$select owner_id from public.pipeline_moves where id = 'uc-it5-reg2a'$$),
  'rows=1:apprentice:NULL:uca:uca',
  'It4-C2-3: move_pipeline_card(registered) on 2-hop Contact promotes sponsor_id and move owner_id to governing Tier-1 uca');

select is(
  pg_temp.reg_vis(2, 'uc_it5_r2p', 'uc-it5-reg2a') || '|' ||
  pg_temp.reg_vis(1, 'uc_it5_r2p', 'uc-it5-reg2a') || '|' ||
  pg_temp.reg_vis(4, 'uc_it5_r2p', 'uc-it5-reg2a'),
  'true:true:1:1:1:true|true:true:1:1:1:true|true:true:1:1:1:true',
  'It4-C2-3: newly registered 2-hop apprentice stays 100% visible across team, people, cards, and moves for Alex, Lena, and Dee');

select is(
  pg_temp.run_as(2, $$delete from public.pipeline_moves where id = 'uc-it5-reg2a'$$) || ':' ||
  pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
                from public.people where id = 'uc_it5_r2p'$$) || ':' ||
  pg_temp.q($$select column_id from public.pipeline_cards where person_id = 'uc_it5_r2p'$$),
  'rows=1:prospect:uca:uca:first_plan',
  'It4-C2-3: Alex cleanly undoes 2-hop registration back to prospect under uca at first_plan');

select is(
  pg_temp.reg_vis(2, 'uc_it5_r2p', 'uc-it5-reg2a') || '|' ||
  pg_temp.reg_vis(1, 'uc_it5_r2p', 'uc-it5-reg2a'),
  'false:true:1:1:0:true|false:true:1:1:0:true',
  'It4-C2-3: post-undo 2-hop prospect remains visible and editable in visible_person_ids() for Alex and Lena');

-- 26..29: 2-hop registration + visibility + undo as upline Lena under Alex (contacts=private, recruiting=edit)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it5_r2p2', 'registered', 'uc-it5-reg2l')$$) || ':' ||
  pg_temp.q($$select biz_class || ':' || coalesce(sponsor_id, 'NULL') from public.people where id = 'uc_it5_r2p2'$$) || ':' ||
  pg_temp.q($$select owner_id from public.pipeline_moves where id = 'uc-it5-reg2l'$$),
  'rows=1:apprentice:uca:uca',
  'It4-C2-3: upline Lena registers 2-hop prospect under contacts=private, recruiting=edit with sponsor_id=uca');

select is(
  pg_temp.reg_vis(1, 'uc_it5_r2p2', 'uc-it5-reg2l') || '|' ||
  pg_temp.reg_vis(4, 'uc_it5_r2p2', 'uc-it5-reg2l') || '|' ||
  pg_temp.reg_vis(2, 'uc_it5_r2p2', 'uc-it5-reg2l'),
  'true:true:1:1:1:true|true:true:1:1:1:true|true:true:1:1:1:true',
  'It4-C2-3: 2-hop apprentice registered under contacts=private stays 100% visible for Lena, Dee, and Alex');

select is(
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it5-reg2l'$$) || ':' ||
  pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
                from public.people where id = 'uc_it5_r2p2'$$),
  'rows=1:prospect:uca:uca',
  'It4-C2-3: upline Lena cleanly undoes 2-hop registration under contacts=private, recruiting=edit');

select is(
  pg_temp.reg_vis(1, 'uc_it5_r2p2', 'uc-it5-reg2l') || '|' ||
  pg_temp.reg_vis(2, 'uc_it5_r2p2', 'uc-it5-reg2l'),
  'false:true:1:1:0:true|false:true:1:1:0:true',
  'It4-C2-3: post-undo 2-hop prospect remains visible and editable under contacts=private, recruiting=edit for Lena and Alex');

-- 30..33: 3-hop registration + visibility + undo as upline Lena under uc_3h_dem (contacts=private, recruiting=edit)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uc_3h_dem';

select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it5_r3p', 'registered', 'uc-it5-reg3l')$$) || ':' ||
  pg_temp.q($$select biz_class || ':' || coalesce(sponsor_id, 'NULL') from public.people where id = 'uc_it5_r3p'$$) || ':' ||
  pg_temp.q($$select owner_id from public.pipeline_moves where id = 'uc-it5-reg3l'$$),
  'rows=1:apprentice:uca:uca',
  'It4-C2-3: upline Lena registers 3-hop prospect under hidden intermediate with sponsor_id=uca and move owner_id=uca');

select is(
  pg_temp.reg_vis(1, 'uc_it5_r3p', 'uc-it5-reg3l') || '|' ||
  pg_temp.reg_vis(4, 'uc_it5_r3p', 'uc-it5-reg3l') || '|' ||
  pg_temp.reg_vis(2, 'uc_it5_r3p', 'uc-it5-reg3l'),
  'true:true:1:1:1:true|true:true:1:1:1:true|true:true:1:1:1:true',
  'It4-C2-3: 3-hop apprentice registered under hidden intermediate stays 100% visible for Lena, Dee, and Alex');

select is(
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it5-reg3l'$$) || ':' ||
  pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
                from public.people where id = 'uc_it5_r3p'$$),
  'rows=1:prospect:uca:uca',
  'It4-C2-3: upline Lena cleanly undoes 3-hop registration back to prospect under uca');

select is(
  pg_temp.reg_vis(1, 'uc_it5_r3p', 'uc-it5-reg3l') || '|' ||
  pg_temp.reg_vis(2, 'uc_it5_r3p', 'uc-it5-reg3l'),
  'false:true:1:1:0:true|false:true:1:1:0:true',
  'It4-C2-3: post-undo 3-hop prospect remains visible and editable for Lena and Alex');

-- ===========================================================================
-- SECTION 12: Iteration 6 Hardening Regressions
--   (It5-C2-1, It5-C2-2, It5-C1-1 [1A/1B/1C], It5-R2-1/C2-3/C1-2, It5-C1-3)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 12A. It5-C2-1: Tier-1 -> Contact demotion & registration undo reparent direct
--      Tier-1 downline up to old.sponsor_id, preserving team subtree & Growth Path PV
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_it6_dm_a', 'ucw', 'Demote Parent', 'apprentice', 'ucl',         null,         (select today - 200 from uct)),
  ('uc_it6_dm_b', 'ucw', 'Demote Child',  'apprentice', 'uc_it6_dm_a', null,         (select today - 50  from uct)),
  ('uc_it6_dm_c', 'ucw', 'Demote Cust',   'customer',   'uc_it6_dm_b', 'uc_it6_dm_b', null),
  ('uc_it6_ru_a', 'ucw', 'Undo Parent',   'prospect',   'uca',         'uca',        null),
  ('uc_it6_ru_b', 'ucw', 'Undo Child',    'apprentice', 'uca',         null,         (select today - 10  from uct)),
  ('uc_it6_ru_c', 'ucw', 'Undo Cust',     'customer',   'uc_it6_ru_b', 'uc_it6_ru_b', null);

insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-it6-s-dm', 'ucw', 'uc_it6_dm_c', 'uc_it6_dm_b', 'Demote Kit', date '2026-07-05', 360, 120),
  ('uc-it6-s-ru', 'ucw', 'uc_it6_ru_c', 'uc_it6_ru_b', 'Undo Kit',   date '2026-07-06', 225, 75);

-- 1: Direct Tier-1 -> Contact demotion reparents direct Tier-1 child to old.sponsor_id & preserves PV
select pg_temp.run_as(1, $$update public.people set biz_class = 'contact' where id = 'uc_it6_dm_a'$$);
select pg_temp.as_login(1);
select is(
  pg_temp.q($$select sponsor_id from public.people where id = 'uc_it6_dm_b'$$) || ':' ||
  ('uc_it6_dm_b' in (select public.visible_team_ids()))::text || ':' ||
  ('uc_it6_dm_b' in (select public.visible_person_ids()))::text || ':' ||
  ('uc_it6_dm_c' in (select public.visible_person_ids()))::text || ':' ||
  (select coalesce(sum(total_pv), 0)::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'uc_it6_dm_b' and month = '2026-07') || ':' ||
  pg_temp.q($$select count(*)::text from public.activity
               where entity_id = 'uc_it6_dm_b' and summary like 'Moved under Lena Leader%'$$),
  'ucl:true:true:true:120.00:1',
  'It5-C2-1: direct Tier-1 -> Contact demotion reparents direct Tier-1 child to sponsor, preserves subtree & 120.00 PV, and logs activity');

-- 2: Registration undo via pipeline_moves_after_delete ALSO reparents direct Tier-1 child & preserves PV
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_it6_ru_a', 'registered', 'uc-it6-mv-ru')$$);
select pg_temp.as_postgres();
update public.people set sponsor_id = 'uc_it6_ru_a' where id = 'uc_it6_ru_b';
select pg_temp.run_as(2, $$delete from public.pipeline_moves where id = 'uc-it6-mv-ru'$$);
select pg_temp.as_login(1);
select is(
  pg_temp.q($$select sponsor_id from public.people where id = 'uc_it6_ru_b'$$) || ':' ||
  ('uc_it6_ru_b' in (select public.visible_team_ids()))::text || ':' ||
  ('uc_it6_ru_b' in (select public.visible_person_ids()))::text || ':' ||
  ('uc_it6_ru_c' in (select public.visible_person_ids()))::text || ':' ||
  (select coalesce(sum(total_pv), 0)::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'uc_it6_ru_b' and month = '2026-07') || ':' ||
  pg_temp.q($$select count(*)::text from public.activity
               where entity_id = 'uc_it6_ru_b' and summary like 'Moved under Alex Apprentice%'$$),
  'uca:true:true:true:75.00:1',
  'It5-C2-1: registration undo reparents direct Tier-1 child to uca, preserves subtree & 75.00 PV, and logs activity');

-- 3: people_after_demote() catalog lock (SECURITY DEFINER, empty search_path, revoked from public/anon/authenticated)
select pg_temp.as_postgres();
select is(
  (select p.prosecdef::text || ':' ||
          coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
          has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
          has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
          has_function_privilege('authenticated', p.oid, 'execute')::text
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname = 'people_after_demote'),
  'true:search_path="":false:false:false',
  'It5-C2-1: people_after_demote() is SECURITY DEFINER with empty search_path and revoked from public/anon/authenticated');

-- ---------------------------------------------------------------------------
-- 12B. It5-C2-2: people_before_delete() resolves governing Tier-1 heir for
--      intermediate Contact deletions (2-hop, 3-hop, cycles, and shared_costs)
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_it6_d2m',    'ucw', 'Del2 Mid',        'contact',    'uca',          'uca',          null),
  ('uc_it6_d2p',    'ucw', 'Del2 Prosp',      'prospect',   'uc_it6_d2m',   'uc_it6_d2m',   null),
  ('uc_it6_d3h1',   'ucw', 'Del3 Hop1',       'contact',    'uca',          'uca',          null),
  ('uc_it6_d3h2',   'ucw', 'Del3 Hop2',       'contact',    'uc_it6_d3h1',  'uc_it6_d3h1',  null),
  ('uc_it6_d3p',    'ucw', 'Del3 Prosp',      'prospect',   'uc_it6_d3h2',  'uc_it6_d3h2',  null),
  ('uc_it6_d3b_h1', 'ucw', 'Del3B Hop1',      'contact',    'uca',          'uca',          null),
  ('uc_it6_d3b_h2', 'ucw', 'Del3B Hop2',      'contact',    'uc_it6_d3b_h1','uc_it6_d3b_h1',null),
  ('uc_it6_d3b_p',  'ucw', 'Del3B Prosp',     'prospect',   'uc_it6_d3b_h2','uc_it6_d3b_h2',null),
  ('uc_it6_cyc1',   'ucw', 'Del Cycle 1',     'contact',    null,           null,           null),
  ('uc_it6_cyc2',   'ucw', 'Del Cycle 2',     'contact',    'uc_it6_cyc1',  'uc_it6_cyc1',  null),
  ('uc_it6_sc_t',   'ucw', 'Cost Tier1',      'apprentice', 'uca',          null,           (select today - 30 from uct)),
  ('uc_it6_sc_c',   'ucw', 'Cost Contact',    'contact',    'uca',          'uca',          null);

update public.people set owner_id = 'uc_it6_cyc2', sponsor_id = 'uc_it6_cyc2' where id = 'uc_it6_cyc1';

insert into public.shared_costs (id, workspace_id, event_id, name, total, owner_id) values
  ('uc-it6-sc1', 'ucw', 'uc_ev1', 'Tier1 Room',   100, 'uc_it6_sc_t'),
  ('uc-it6-sc2', 'ucw', 'uc_ev1', 'Contact Room', 50,  'uc_it6_sc_c');

-- 4: 2-hop intermediate Contact deletion moves child Contact cleanly under Alex
select pg_temp.run_as(2, $$delete from public.people where id = 'uc_it6_d2m'$$);
select is(
  pg_temp.q($$select coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
                from public.people where id = 'uc_it6_d2p'$$) || ':' ||
  (select ('uc_it6_d2p' in (select public.visible_person_ids()))::text) || ':' ||
  pg_temp.q($$select count(*)::text from public.activity
               where entity_id = 'uc_it6_d2p' and summary like 'Moved under Alex Apprentice%'$$),
  'uca:uca:true:1',
  'It5-C2-2 (2-hop): deleting intermediate Contact moves child Contact under Alex and keeps visible to Alex');

select pg_temp.as_login(1);
select is(('uc_it6_d2p' in (select public.visible_person_ids())), true,
  'It5-C2-2 (2-hop): child Contact remains visible to upline Lena after intermediate Contact deletion');

-- 5: 3-hop Hop1 deletion moves Hop2 under Alex and keeps both Hop2 and ThreeP visible to Alex and Lena
select pg_temp.run_as(2, $$delete from public.people where id = 'uc_it6_d3h1'$$);
select pg_temp.as_login(2);
select is(
  pg_temp.q($$select coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
                from public.people where id = 'uc_it6_d3h2'$$) || ':' ||
  ('uc_it6_d3h2' in (select public.visible_person_ids()))::text || ':' ||
  ('uc_it6_d3p'  in (select public.visible_person_ids()))::text,
  'uca:uca:true:true',
  'It5-C2-2 (3-hop Hop1 delete): Hop2 moves under Alex and both Hop2 & ThreeP stay visible to Alex');

-- 6: 3-hop Hop2 deletion resolves governing Tier-1 ancestor Alex through Hop1
select pg_temp.run_as(2, $$delete from public.people where id = 'uc_it6_d3b_h2'$$);
select pg_temp.as_login(1);
select is(
  pg_temp.q($$select coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
                from public.people where id = 'uc_it6_d3b_p'$$) || ':' ||
  ('uc_it6_d3h2'  in (select public.visible_person_ids()))::text || ':' ||
  ('uc_it6_d3p'   in (select public.visible_person_ids()))::text || ':' ||
  ('uc_it6_d3b_p' in (select public.visible_person_ids()))::text,
  'uca:uca:true:true:true',
  'It5-C2-2 (3-hop Hop2 delete): ThreeP resolves to governing Tier-1 uca and all 3-hop descendants stay visible to Lena');

-- 7: 2-node Contact cycle deletion terminates cleanly with NULL heir (never self-ownership)
select pg_temp.as_postgres();
delete from public.people where id = 'uc_it6_cyc1';
select is(
  (select coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL')
     from public.people where id = 'uc_it6_cyc2'),
  'NULL:NULL',
  'It5-C2-2 (cycle safety): deleting node in 2-node Contact cycle terminates cleanly without creating self-ownership');

-- 8: shared_costs reassignment stays strictly scoped to Tier-1 deletions (not Contact deletions)
delete from public.people where id = 'uc_it6_sc_t';
delete from public.people where id = 'uc_it6_sc_c';
select is(
  (select coalesce(owner_id, 'NULL') from public.shared_costs where id = 'uc-it6-sc1') || ':' ||
  (select coalesce(owner_id, 'NULL') from public.shared_costs where id = 'uc-it6-sc2'),
  'uca:NULL',
  'It5-C2-2: shared_costs reassignment stays scoped strictly to Tier-1 deletions (Contact delete leaves FK ON DELETE SET NULL)');

-- ---------------------------------------------------------------------------
-- 12C. It5-C1-1: Asymmetric-privacy upline_privacy bypass guards on public.people
--      (1A ownership hijack, 1B direct promotion, 1C cascade DELETE & can_delete_contact)
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it6_dual1',   'ucw', 'Asym Dual 1H',   'customer', 'uca', 'uca'),
  ('uc_it6_prosp1',  'ucw', 'Asym Prosp 1H',  'prospect', 'uca', 'uca'),
  ('uc_it6_pure1',   'ucw', 'Asym Pure 1H',   'customer', 'uca', 'uca'),
  ('uc_it6_nosale',  'ucw', 'Asym NoSale 1H', 'contact',  'uca', 'uca'),
  ('uc_it6_lown',    'ucw', 'Lena Own Delg',  'contact',  'ucl', 'ucl'),
  ('uc_it6_openxfr', 'ucw', 'Open Xfer Cont', 'contact',  'uca', 'uca'),
  ('uc_it6_selfdel', 'ucw', 'Alex Self Del',  'customer', 'uca', 'uca'),
  ('uc_it6_opendel', 'ucw', 'Open Upline Del','customer', 'uca', 'uca'),
  ('uc_it6_reg_s',   'ucw', 'Reg Priv Dual',  'customer', 'uca', 'uca'),
  ('uc_it6_reg_u',   'ucw', 'Reg Undo Dual',  'customer', 'uca', 'uca'),
  ('uc_it6_cyc_d1',  'ucw', 'DelChk Cyc1',    'contact',  null,  null),
  ('uc_it6_cyc_d2',  'ucw', 'DelChk Cyc2',    'contact',  'uc_it6_cyc_d1', 'uc_it6_cyc_d1');

update public.people set owner_id = 'uc_it6_cyc_d2', sponsor_id = 'uc_it6_cyc_d2' where id = 'uc_it6_cyc_d1';

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it6_dual1', 'ucw', 'first_plan'),
  ('uc_it6_reg_s', 'ucw', 'first_plan'),
  ('uc_it6_reg_u', 'ucw', 'first_plan');

insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_it6_dual1', 'ucw', 'first_sale'),
  ('uc_it6_reg_u', 'ucw', 'first_sale');

insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-it6-cn-cust', 'ucw', 'uc_it6_dual1', 'uca', 'SECRET CUST NOTE'),
  ('uc-it6-cn-regu', 'ucw', 'uc_it6_reg_u', 'uca', 'SECRET REGU CUST NOTE');

insert into public.card_notes (id, workspace_id, person_id, author_id, body) values
  ('uc-it6-cn-rec',  'ucw', 'uc_it6_dual1', 'uca', 'SECRET REC NOTE');

insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-it6-s-dual', 'ucw', 'uc_it6_dual1',   'uca', 'Asym Pack', date '2026-09-05', 600, 200),
  ('uc-it6-s-self', 'ucw', 'uc_it6_selfdel', 'uca', 'Self Pack', date '2026-09-06', 30,  10);

-- 9: 1A forward asymmetry (contacts=private, recruiting=edit, sales=detailed) blocks owner_id & sponsor_id hijack
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl' where id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it6_prosp1'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set owner_id = 'ucd' where id = 'uc_it4_leaf'$$) || ':' ||
  (select count(*)::text from public.customer_cards where entry_id = 'uc_it6_dual1') || ':' ||
  (select count(*)::text from public.card_notes where id = 'uc-it6-cn-cust') || ':' ||
  (select count(*)::text from public.sales where id = 'uc-it6-s-dual'),
  '42501:42501:42501:0:0:0',
  'It5-C1-1 (1A forward): Lena & deputy Dee blocked (42501) from hijacking 1-hop/2-hop Contacts; private cards/notes/sales stay 0');

-- 10: 1A forward view-only (contacts=view, recruiting=edit) blocks hijack
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl' where id = 'uc_it6_dual1'$$),
  '42501',
  'It5-C1-1 (1A view-only): Lena blocked (42501) from hijacking Contact under contacts_access=view, recruiting_access=edit');

-- 11: 1A' reverse asymmetry (contacts=edit, recruiting=private or view) blocks hijack on BOTH dual & pure contacts (zero oracle)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl' where id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl' where id = 'uc_it6_pure1'$$) || ':' ||
  (select count(*)::text from public.pipeline_cards where person_id = 'uc_it6_dual1') || ':' ||
  (select count(*)::text from public.card_notes where id = 'uc-it6-cn-rec') || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set recruiting_access = 'view' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl' where id = 'uc_it6_dual1'$$),
  '42501:42501:0:0:rows=1:42501',
  'It5-C1-1 (1A reverse): Lena blocked (42501) from hijacking under recruiting_access=private/view; private recruiting cards/notes stay 0');

-- 12: 1A'' sales asymmetry (contacts=edit, recruiting=edit, sales=totals_only) blocks hijack unconditionally (zero sales oracle)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl' where id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl' where id = 'uc_it6_nosale'$$),
  '42501:42501',
  'It5-C1-1 (1A totals_only): Lena blocked (42501) from hijacking both with-sales and no-sales contacts (zero existence oracle)');

-- 13: 1A 3-hop stale intermediate privacy blocks hijack for BOTH upline Lena AND governing owner Alex
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uc_3h_dem';
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl' where id = 'uc_3h_c3'$$) || ':' ||
  pg_temp.try_as(2, $$update public.people set owner_id = 'uca' where id = 'uc_3h_c3'$$),
  '42501:42501',
  'It5-C1-1 (1A 3-hop): both Lena and governing owner Alex blocked (42501) from hijacking 3-hop Contact past private intermediate');

-- 14: 1A preserves legitimate own-contact delegation (even under self-privacy) & open downline transfer
select pg_temp.run_as(1, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('ucl', 'ucw', 'private', 'private', 'totals_only')
  on conflict (person_id) do update set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca' where id = 'uc_it6_lown'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucb' where id = 'uc_it6_openxfr'$$),
  'rows=1:rows=1',
  'It5-C1-1 (1A legit): own-contact delegation (even under self-privacy) and open downline transfer still succeed');
select pg_temp.run_as(1, $$delete from public.upline_privacy where person_id = 'ucl'$$);

-- 15: 1B direct promotion blocked under recruiting_access=private and view (private recruiting cards/notes stay hidden)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'ibo',        owner_id = null, sponsor_id = 'uca' where id = 'uc_it6_dual1'$$) || ':' ||
  (select count(*)::text from public.pipeline_cards where person_id = 'uc_it6_dual1') || ':' ||
  (select count(*)::text from public.card_notes where id = 'uc-it6-cn-rec') || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set recruiting_access = 'view' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it6_dual1'$$),
  '42501:42501:0:0:rows=1:42501',
  'It5-C1-1 (1B direct promote): Lena blocked (42501) from directly promoting Contact under recruiting=private/view; cards/notes stay 0');

-- 16: 1B under contacts=private, recruiting=edit: move_pipeline_card(registered) SUCCEEDS;
--     direct Contact->Tier-1 promote (both sponsor-hijacking and sponsor-preserving) AND demote-to-Lena hijack ALL fail 42501
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'ucl' where id = 'uc_it6_reg_s'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it6_reg_s'$$) || ':' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it6_reg_s', 'registered', 'uc-it6-mv-regs')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it6_reg_s'$$),
  '42501:42501:rows=1:42501',
  'It5-C1-1/It6-D2 (1B): contacts=private + recruiting=edit allows move_pipeline_card(registered) and blocks direct promote & demote-to-Lena hijack');

-- 17: 1B+undo chain guard: registering dual Contact blocks upline re-sponsor (42501); even if re-sponsored
--     prior to privacy activation, registration undo restores original registering owner uca (private customer_cards stay 0)
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it6_reg_u', 'registered', 'uc-it6-mv-regu')$$);
select pg_temp.as_postgres();
select is(
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it6_reg_u'$$) || ':' ||
  (select case when pg_temp.q($$update public.people set sponsor_id = 'ucl' where id = 'uc_it6_reg_u' returning sponsor_id$$) = 'ucl'
               then pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it6-mv-regu'$$)
               else 'ERR' end) || ':' ||
  pg_temp.q($$select coalesce(owner_id, 'NULL') || ':' || coalesce(sponsor_id, 'NULL') from public.people where id = 'uc_it6_reg_u'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 where exists (select 1 from public.customer_cards where entry_id = 'uc_it6_reg_u')$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 where exists (select 1 from public.card_notes where id = 'uc-it6-cn-regu')$$)),
  '42501:rows=1:uca:uca:rows=0:rows=0',
  'It5-C1-1/It6-D2 (1B undo chain): upline re-sponsor blocked (42501) and undo restores original registering owner uca so private customer cards/notes stay hidden');

-- 18: 1C cascade DELETE PV wipe blocked under contacts=private, sales=totals_only, recruiting=edit (Lena & Deputy Dee)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'totals_only', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_it6_dual1'$$) || ':' ||
  (select total_pv::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-09') || ':' ||
  pg_temp.q($$select count(*)::text from public.people where id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.customer_cards where entry_id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.sales where id = 'uc-it6-s-dual'$$),
  'rows=0:rows=0:210.00:1:1:1',
  'It5-C1-1 (1C): Lena & Dee cascade DELETE blocked (rows=0); totals_only PV (210.00) and customer_cards/sales stay 100% intact');

-- 19: 1C cascade DELETE blocked under reverse asymmetry AND under totals_only alone (even on a no-sales contact -> zero oracle)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it6_dual1'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it6_nosale'$$),
  'rows=0:rows=1:rows=0:rows=0',
  'It5-C1-1 (1C): cascade DELETE blocked under recruiting=private and unconditionally under totals_only (zero sales oracle)');

-- 20: 1C cascade DELETE blocked for crossline transferee Xavier & upline Lena when Contact carries another seller's unwritable sales
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_it6_xfr_del', 'ucw', 'Xfer Del Guard', 'customer', 'uca', 'uca');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-it6-s-xfrdel', 'ucw', 'uc_it6_xfr_del', 'uca', 'Hist Pack', date '2026-08-10', 450, 150);
update public.people set owner_id = 'ucx', sponsor_id = 'ucx' where id = 'uc_it6_xfr_del';
select is(
  pg_temp.run_as(5, $$delete from public.people where id = 'uc_it6_xfr_del'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.sales where id = 'uc-it6-s-xfrdel'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it5_xfr'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.sales where id = 'uc-it5-s-xfr'$$),
  'rows=0:1:rows=0:1',
  'It5-C1-1 (1C cross-seller PV): crossline Xavier and totals_only-upline Lena cannot cascade-wipe Alex historical sales');

-- 21: 1C owner self-delete preserved under self-private/totals_only AND open upline delete preserved
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(2, $$delete from public.people where id = 'uc_it6_selfdel'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it6_opendel'$$),
  'rows=1:rows=1:rows=1',
  'It5-C1-1 (1C legit): owner self-delete under self-privacy and open upline delete both succeed');

-- 22: can_delete_contact direct-RPC NULL, spoofed-owner, self, Tier-1, and cycle checks fail strictly closed to false
select pg_temp.as_login(1);
select is(
  coalesce(public.can_delete_contact(null, 'uc_k1')::text, 'NULL') || ':' ||
  coalesce(public.can_delete_contact('uca', null)::text, 'NULL') || ':' ||
  coalesce(public.can_delete_contact(null, null)::text, 'NULL') || ':' ||
  coalesce(public.can_delete_contact('ucl', 'uc_k1')::text, 'NULL') || ':' ||
  coalesce(public.can_delete_contact('ucl', 'ucl')::text, 'NULL') || ':' ||
  coalesce(public.can_delete_contact('ucl', 'uca')::text, 'NULL') || ':' ||
  coalesce(public.can_delete_contact('uc_it6_cyc_d2', 'uc_it6_cyc_d1')::text, 'NULL'),
  'false:false:false:false:false:false:false',
  'It5-C1-1 (1C): can_delete_contact returns strict non-null false on NULLs, spoofed owner, self, Tier-1, and cycles');

-- 23: can_delete_contact direct-RPC role/oracle matrix (crossline, downline, candidate, cross-workspace, service_role, anon)
select pg_temp.as_login(5);
select is(public.can_delete_contact('uca', 'uc_k1'), false,
  'It5-C1-1 (1C): crossline Xavier gets false from can_delete_contact (zero oracle)');
select pg_temp.as_login(3);
select is(public.can_delete_contact('uca', 'uc_k1'), false,
  'It5-C1-1 (1C): downline Bea gets false from can_delete_contact');
select pg_temp.as_login(6);
select is(public.can_delete_contact('uca', 'uc_k1'), false,
  'It5-C1-1 (1C): candidate Cal gets false from can_delete_contact');
select pg_temp.as_login(1);
select is(public.can_delete_contact('ucz1', 'ucz1'), false,
  'It5-C1-1 (1C): cross-workspace target returns false from can_delete_contact');
select pg_temp.as_postgres();
select set_config('role', 'service_role', true);
select is(public.can_delete_contact('uca', 'uc_k1'), false,
  'It5-C1-1 (1C): service_role gets strict false from can_delete_contact');
select pg_temp.as_postgres();
select set_config('role', 'anon', true);
select is(pg_temp.try($$select public.can_delete_contact('uca', 'uc_k1')$$), '42501',
  'It5-C1-1 (1C): anon is denied EXECUTE on can_delete_contact (42501)');

-- 24: can_delete_contact catalog lock
select pg_temp.as_postgres();
select is(
  (select p.prosecdef::text || ':' ||
          coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
          has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
          has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
          has_function_privilege('authenticated', p.oid, 'execute')::text
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname = 'can_delete_contact'),
  'true:search_path="":false:false:true',
  'It5-C1-1 (1C): can_delete_contact is SECURITY DEFINER with empty search_path and granted ONLY to authenticated');

-- ---------------------------------------------------------------------------
-- 12D. It5-R2-1 / It5-C2-3 / It5-C1-2: Recruiting agent tools resolve custom
--      steps via governing Tier-1 owner on 2-hop & 3-hop chains with ZERO hidden owner.id leak
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.pipeline_steps (id, workspace_id, owner_id, band, label, position) values
  ('uc_it6_step_a', 'ucw', 'uca', 'first_meeting', 'Alex Custom Step', 1),
  ('uc_it6_step_l', 'ucw', 'ucl', 'first_meeting', 'Lena Custom Step', 2);

-- 2-hop: Lena -> Alex (contacts=private, recruiting=edit) -> hidden uc_it4_mid -> uc_it4_leaf
update public.upline_privacy
   set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed'
 where person_id = 'uca';
update public.upline_privacy
   set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed'
 where person_id = 'uc_3h_dem';

-- 25: 2-hop Lena agent_list_pipeline_columns shows both custom steps & governing owner uca (zero hidden uc_it4_mid leak)
select pg_temp.as_connector(1, 1);
select is(
  (select exists (select 1 from jsonb_array_elements(d -> 'columns') e where e ->> 'id' = 'uc_it6_step_a')::text || ':' ||
          exists (select 1 from jsonb_array_elements(d -> 'columns') e where e ->> 'id' = 'uc_it6_step_l')::text || ':' ||
          (d -> 'owner' ->> 'id') || ':' || coalesce(d -> 'owner' ->> 'full_name', 'NULL')
     from (select public.agent_list_pipeline_columns('uc_it4_leaf') as d) q),
  'true:true:uca:Alex Apprentice',
  'It5-R2-1 (2-hop): agent_list_pipeline_columns includes Alex & Lena custom steps and redacts hidden intermediate to governing owner uca');

-- 26: 2-hop Lena agent_move_pipeline_card succeeds on Alex custom step with real label & governing owner uca
select is(
  (select coalesce(d ->> 'error', 'OK') || ':' ||
          (d -> 'column' ->> 'id') || ':' || (d -> 'column' ->> 'name') || ':' ||
          (d -> 'owner' ->> 'id') || ':' || coalesce(d -> 'owner' ->> 'full_name', 'NULL')
     from (select public.agent_move_pipeline_card('uc_it4_leaf', 'uc_it6_step_a') as d) q),
  'OK:uc_it6_step_a:Alex Custom Step:uca:Alex Apprentice',
  'It5-R2-1/C2-3 (2-hop): agent_move_pipeline_card moves uc_it4_leaf to Alex custom step with real label and governing owner uca');

-- 27: 2-hop Lena agent_get_card & agent_list_cards display real custom step name (not Removed column) and no hidden owner.id
select is(
  (select (g -> 'column' ->> 'name') || ':' || (g -> 'owner' ->> 'id') || ':' ||
          (select (e -> 'column' ->> 'name') || ':' || (e -> 'owner' ->> 'id')
             from jsonb_array_elements(l -> 'cards') e
            where e -> 'person' ->> 'id' = 'uc_it4_leaf')
     from (select public.agent_get_card('uc_it4_leaf', 'recruiting') as g,
                  public.agent_list_cards('recruiting', null, false, false, null, null, false, 'It4 Leaf', 50, 0) as l) q),
  'Alex Custom Step:uca:Alex Custom Step:uca',
  'It5-R2-1/C1-2 (2-hop): agent_get_card and agent_list_cards show real custom step label and governing owner uca (zero hidden id leak)');

-- 28: 2-hop Lena moves uc_it4_leaf to Lena's own custom step & displays real label
select is(
  (select coalesce(m ->> 'error', 'OK') || ':' || (g -> 'column' ->> 'name') || ':' || (g -> 'owner' ->> 'id')
     from (select public.agent_move_pipeline_card('uc_it4_leaf', 'uc_it6_step_l') as m) q1,
          lateral (select public.agent_get_card('uc_it4_leaf', 'recruiting') as g) q2),
  'OK:Lena Custom Step:uca',
  'It5-R2-1 (2-hop): agent_move_pipeline_card moves uc_it4_leaf to Lena custom step and agent_get_card displays Lena Custom Step');

-- 3-hop: Alex (open) -> uc_3h_dem (contacts=private, recruiting=edit) -> hidden uc_3h_c2 -> dual uc_3h_c3
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'edit',    recruiting_access = 'edit' where person_id = 'uca';
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uc_3h_dem';

-- 29: 3-hop governing owner Alex agent_list_pipeline_columns shows both custom steps & owner uca (zero hidden uc_3h_c2 leak)
select pg_temp.as_connector(2, 2);
select is(
  (select exists (select 1 from jsonb_array_elements(d -> 'columns') e where e ->> 'id' = 'uc_it6_step_a')::text || ':' ||
          exists (select 1 from jsonb_array_elements(d -> 'columns') e where e ->> 'id' = 'uc_it6_step_l')::text || ':' ||
          (d -> 'owner' ->> 'id') || ':' || coalesce(d -> 'owner' ->> 'full_name', 'NULL')
     from (select public.agent_list_pipeline_columns('uc_3h_c3') as d) q),
  'true:true:uca:Alex Apprentice',
  'It5-R2-1 (3-hop): governing owner Alex agent_list_pipeline_columns shows custom steps and redacts hidden uc_3h_c2 to uca');

-- 30: 3-hop governing owner Alex agent_move_pipeline_card & agent_get_card resolve Alex custom step cleanly
select is(
  (select coalesce(m ->> 'error', 'OK') || ':' || (g -> 'column' ->> 'name') || ':' || (g -> 'owner' ->> 'id')
     from (select public.agent_move_pipeline_card('uc_3h_c3', 'uc_it6_step_a') as m) q1,
          lateral (select public.agent_get_card('uc_3h_c3', 'recruiting') as g) q2),
  'OK:Alex Custom Step:uca',
  'It5-R2-1/C2-3 (3-hop): governing owner Alex moves uc_3h_c3 to own custom step and sees Alex Custom Step (zero uc_3h_c2 leak)');

-- 31: 3-hop upline Lena agent_list_pipeline_columns, agent_move_pipeline_card, agent_get_card all resolve cleanly
select pg_temp.as_connector(1, 1);
select is(
  (select exists (select 1 from jsonb_array_elements(lc -> 'columns') e where e ->> 'id' = 'uc_it6_step_a')::text || ':' ||
          (lc -> 'owner' ->> 'id') || ':' ||
          coalesce(m ->> 'error', 'OK') || ':' ||
          (g -> 'column' ->> 'name') || ':' || (g -> 'owner' ->> 'id')
     from (select public.agent_list_pipeline_columns('uc_3h_c3') as lc,
                  public.agent_move_pipeline_card('uc_3h_c3', 'uc_it6_step_l') as m) q1,
          lateral (select public.agent_get_card('uc_3h_c3', 'recruiting') as g) q2),
  'true:uca:OK:Lena Custom Step:uca',
  'It5-R2-1/C1-2 (3-hop): upline Lena resolves custom steps and governing owner uca cleanly on 3-hop card');

-- 32: Visible intermediate owner (Cal Candidate ucc) is preserved unchanged (052/068 parity)
select pg_temp.as_connector(1, 1);
select is(
  (public.agent_list_pipeline_columns('uc_co') -> 'owner' ->> 'id') || ':' ||
  (public.agent_get_card('uc_co', 'recruiting') -> 'owner' ->> 'id'),
  'ucc:ucc',
  'It5-R2-1: visible intermediate owner ucc is preserved unchanged in agent_list_pipeline_columns and agent_get_card');

-- ---------------------------------------------------------------------------
-- 12E. It5-C1-3: STABLE person_on_recruiting() snapshot bug in can_edit_contact()
--      (cardless prospect downgrade blocked under contacts=private, recruiting=edit)
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca';

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it6_p1',    'ucw', 'Cardless 1H Prosp', 'prospect', 'uca',        'uca'),
  ('uc_it6_p2',    'ucw', 'Cardless 2H Prosp', 'prospect', 'uc_it4_mid', 'uc_it4_mid'),
  ('uc_it6_pdrop', 'ucw', 'Dropped Card Prosp','prospect', 'uca',        'uca'),
  ('uc_it6_pact',  'ucw', 'Active Card Prosp', 'prospect', 'uca',        'uca'),
  ('uc_it6_xdual', 'ucw', 'Crossline Dual',    'customer', 'ucx',        'ucx');

insert into public.pipeline_cards (person_id, workspace_id, column_id, dropped_at) values
  ('uc_it6_pdrop', 'ucw', 'not_now',    now()),
  ('uc_it6_pact',  'ucw', 'first_plan', null),
  ('uc_it6_xdual', 'ucw', 'first_plan', null);

-- 33: 1-hop cardless prospect downgrade to customer/contact fails 42501; notes edit still succeeds
select pg_temp.as_login(1);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_it6_p1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact'  where id = 'uc_it6_p1'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'uc_it6_p1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set notes = 'still prospect' where id = 'uc_it6_p1'$$),
  '42501:42501:prospect:rows=1',
  'It5-C1-3 (1-hop): cardless prospect downgrade to customer/contact fails 42501 while prospect notes edit succeeds');

-- 34: 2-hop cardless prospect downgrade under hidden intermediate fails 42501
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_it6_p2'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact'  where id = 'uc_it6_p2'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'uc_it6_p2'$$),
  '42501:42501:prospect',
  'It5-C1-3 (2-hop): cardless 2-hop prospect downgrade to customer/contact fails 42501');

-- 35: Dropped-card prospect downgrade fails 42501
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_it6_pdrop'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact'  where id = 'uc_it6_pdrop'$$),
  '42501:42501',
  'It5-C1-3: dropped-card prospect downgrade to customer/contact fails 42501');

-- 36: Active-card dual-board prospect blocks upline prospect->customer conversion under contacts=private (It9-D6),
--     while once owner converts it to customer, Lena still edits recruiting/shared notes (active pipeline_cards) and cannot wipe back to prospect
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_it6_pact'$$) || ':' ||
  pg_temp.run_as(2, $$update public.people set biz_class = 'customer' where id = 'uc_it6_pact'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set notes = 'dual editable' where id = 'uc_it6_pact'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect' where id = 'uc_it6_pact'$$),
  '42501:rows=1:rows=1:42501',
  'It5-C1-3/It9-D6: active-card dual contact blocks upline customer-track biz_class toggle under contacts=private while keeping shared notes editable');

-- 37: Direct-RPC crossline pipeline_cards oracle check on can_edit_contact(p_owner_id, p_person_id, 'customer')
select pg_temp.as_login(1);
select is(
  public.can_edit_contact('uca', 'uc_it6_xdual', 'customer'),
  false,
  'It5-C1-3: can_edit_contact(uca, crossline_dual, customer) returns false (zero crossline pipeline_cards oracle)');

-- ===========================================================================
-- SECTION 13: Iteration 7 Hardening Regressions (It6-D1..It6-D5)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 13A. It6-D1: can_delete_team_member() & "remove visible people" Tier-1 hardening
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_it7_priv_t1',   'ucw', 'Priv Tier1 Down',  'apprentice', 'uca',            null,            (select today - 80 from uct)),
  ('uc_it7_priv_c',    'ucw', 'Priv Tier1 Cust',  'customer',   'uc_it7_priv_t1', 'uc_it7_priv_t1', null),
  ('uc_it7_dual_del',  'ucw', 'Promote Del Dual', 'customer',   'uca',            'uca',           null),
  ('uc_it7_reg_del',   'ucw', 'Promote Del NoSl', 'customer',   'uca',            'uca',           null),
  ('uc_it7_prereg_t1', 'ucw', 'PreReg Tier1',     'apprentice', 'uca',            null,            (select today - 40 from uct)),
  ('uc_it7_t1_race',   'ucw', 'Race Reg Tier1',   'customer',   'uca',            'uca',           null),
  ('uc_it7_open_t1',   'ucw', 'Open Tier1 Del',   'apprentice', 'uca',            null,            (select today - 20 from uct)),
  ('uc_it7_own_t1',    'ucw', 'Own Tier1 Del',    'apprentice', 'uca',            null,            (select today - 15 from uct)),
  ('uc_it7_sub_open',  'ucw', 'Sub Open Tier1',   'apprentice', 'ucb',            null,            (select today - 12 from uct)),
  ('uc_it7_t1_cyc1',   'ucw', 'T1 Cycle 1',       'apprentice', null,             null,            (select today - 30 from uct)),
  ('uc_it7_t1_cyc2',   'ucw', 'T1 Cycle 2',       'apprentice', 'uc_it7_t1_cyc1', null,            (select today - 25 from uct));

update public.people set sponsor_id = 'uc_it7_t1_cyc2' where id = 'uc_it7_t1_cyc1';

insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values
  ('uc_it7_priv_t1', 'ucw', 'private', 'private', 'totals_only');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it7_dual_del', 'ucw', 'first_plan'),
  ('uc_it7_reg_del',  'ucw', 'first_plan'),
  ('uc_it7_t1_race',  'ucw', 'first_plan');

insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_it7_dual_del', 'ucw', 'first_sale'),
  ('uc_it7_reg_del',  'ucw', 'first_sale'),
  ('uc_it7_t1_race',  'ucw', 'first_sale');

insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-it7-cn-dual', 'ucw', 'uc_it7_dual_del', 'uca', 'SECRET IT7 CUST NOTE'),
  ('uc-it7-cn-race', 'ucw', 'uc_it7_t1_race',  'uca', 'SECRET IT7 RACE NOTE');

insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-it7-s-priv',   'ucw', 'uc_it7_priv_c',    'uc_it7_priv_t1', 'Priv T1 Pack',  date '2026-12-02', 900, 300),
  ('uc-it7-s-dual',   'ucw', 'uc_it7_dual_del',  'uca',            'Dual Del Pack', date '2026-12-03', 750, 250),
  ('uc-it7-s-prereg', 'ucw', 'uc_it7_prereg_t1', 'uca',            'PreReg T1 Kit', date '2026-12-04', 150, 50);

-- 1: 1-step delete of private Tier-1 downline blocked for member Alex, Leader Lena, and Deputy Dee (It6-C2-4)
select is(
  pg_temp.run_as(2, $$delete from public.people where id = 'uc_it7_priv_t1'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it7_priv_t1'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_it7_priv_t1'$$) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.people where id = 'uc_it7_priv_c'$$)) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.sales where id = 'uc-it7-s-priv'$$)) || ':' ||
  pg_temp.q($$select count(*)::text || ':' || min(person_id) from public.sales where id = 'uc-it7-s-priv'$$),
  'rows=0:rows=0:rows=0:rows=0:rows=0:1:uc_it7_priv_t1',
  'It6-D1 (It6-C2-4): 1-step hard-DELETE of private Tier-1 downline blocked for Alex, Lena, and Dee; private customer & totals_only sale stay protected');

-- 2: 2-step move_pipeline_card(registered) -> DELETE blocked for Lena & Deputy Dee; totals_only PV stays exact (It6-P1-2)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'totals_only', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it7_dual_del', 'registered', 'uc-it7-mv-dd')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it7_dual_del'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_it7_dual_del'$$) || ':' ||
  (select total_pv::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-12') || ':' ||
  pg_temp.q($$select count(*)::text from public.people where id = 'uc_it7_dual_del'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.customer_cards where entry_id = 'uc_it7_dual_del'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.card_notes where id = 'uc-it7-cn-dual'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.sales where id = 'uc-it7-s-dual'$$),
  'rows=1:rows=0:rows=0:300.00:1:1:1:1',
  'It6-D1 (It6-P1-2): 2-step promote -> DELETE blocked for Lena & Dee; totals_only PV (300.00) and customer cards/notes/sales stay intact');

-- 3: Zero existence oracle on 0-sale promoted Tier-1 under contacts=private, sales=detailed, recruiting=edit
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it7_reg_del', 'registered', 'uc-it7-mv-rd')$$);
select pg_temp.as_login(1);
select is(
  public.can_delete_team_member('uc_it7_reg_del')::text || ':' ||
  public.can_delete_team_member('uc_it7_dual_del')::text || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it7_reg_del'$$),
  'false:false:rows=0',
  'It6-D1: promoted Tier-1 delete under private sponsor returns false/rows=0 unconditionally (zero existence oracle on hidden cards/sales)');

-- 4: Former-customer Tier-1 carrying totals_only pre-reg sale blocked even after open-phase re-sponsor to Lena
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it7_prereg_t1'$$);
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'totals_only', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it7_prereg_t1'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_it7_prereg_t1'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.sales where id = 'uc-it7-s-prereg'$$),
  'rows=0:rows=0:1',
  'It6-D1: former-customer Tier-1 with totals_only pre-reg sale cannot be hard-deleted even after open-phase re-sponsor');

-- 5: T1-open -> register -> re-sponsor -> T2-privacy-ON -> T3-delete blocked via pm_owners check
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it7_t1_race', 'registered', 'uc-it7-mv-race')$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it7_t1_race'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', sales_access = 'detailed', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it7_t1_race'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_it7_t1_race'$$),
  'rows=1:rows=1:rows=1:rows=0:rows=0',
  'It6-D1: T1-open -> register -> re-sponsor -> T2-privacy-ON -> T3-delete blocked (rows=0) for Lena & Dee via pipeline_moves owner check');

-- 6: Deputy cannot delete own leader; owner self-privacy still deletes own open downlines; open upline delete still succeeds
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select pg_temp.as_login(4);
select is(
  public.can_delete_team_member('ucl')::text || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'ucl'$$) || ':' ||
  pg_temp.run_as(2, $$delete from public.people where id = 'uc_it7_own_t1'$$) || ':' ||
  pg_temp.run_as(2, $$delete from public.people where id = 'uc_it7_sub_open'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it7_open_t1'$$),
  'false:rows=0:rows=1:rows=1:rows=1:rows=1',
  'It6-D1: deputy cannot delete own leader, owner under self-privacy can delete own open downlines, and open upline Tier-1 delete succeeds');

-- 7: can_delete_team_member NULL, self, non-Tier-1, nonexistent, cycle -> strict non-null false
select pg_temp.as_login(1);
select is(
  coalesce(public.can_delete_team_member(null)::text, 'NULL') || ':' ||
  coalesce(public.can_delete_team_member('ucl')::text, 'NULL') || ':' ||
  coalesce(public.can_delete_team_member('uc_c1')::text, 'NULL') || ':' ||
  coalesce(public.can_delete_team_member('no_such_id')::text, 'NULL') || ':' ||
  coalesce(public.can_delete_team_member('uc_it7_t1_cyc1')::text, 'NULL'),
  'false:false:false:false:false',
  'It6-D1: can_delete_team_member returns strict non-null false on NULL, self, Contact, nonexistent, and Tier-1 cycles');

-- 8..11: can_delete_team_member role/oracle matrix (crossline, downline, candidate, cross-workspace, service_role, anon)
select pg_temp.as_login(5);
select is(public.can_delete_team_member('uca'), false,
  'It6-D1: crossline Xavier gets false from can_delete_team_member');
select pg_temp.as_login(3);
select is(public.can_delete_team_member('uca'), false,
  'It6-D1: downline Bea gets false from can_delete_team_member');
select pg_temp.as_login(6);
select is(public.can_delete_team_member('uca'), false,
  'It6-D1: candidate Cal gets false from can_delete_team_member');
select pg_temp.as_login(1);
select is(
  coalesce(public.can_delete_team_member('ucz1')::text, 'NULL') || ':' ||
  (select coalesce(public.can_delete_team_member('uca')::text, 'NULL')
     from (select set_config('role', 'service_role', true), set_config('request.jwt.claims', '', true)) s) || ':' ||
  (select pg_temp.try($$select public.can_delete_team_member('uca')$$)
     from (select set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) a),
  'false:false:42501',
  'It6-D1: can_delete_team_member returns false for cross-workspace & service_role and 42501 for anon');

-- 12: can_delete_team_member catalog lock
select pg_temp.as_postgres();
select is(
  (select p.prosecdef::text || ':' ||
          coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
          has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
          has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
          has_function_privilege('authenticated', p.oid, 'execute')::text
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname = 'can_delete_team_member'),
  'true:search_path="":false:false:true',
  'It6-D1: can_delete_team_member is SECURITY DEFINER with empty search_path and granted ONLY to authenticated');

-- ---------------------------------------------------------------------------
-- 13B. It6-D2: Tier-1 Escalation, Re-Sponsor & Demote Guards in people_guard()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_it7_es_d1',     'ucw', 'Esc Dual 1',     'customer',   'uca',          'uca',          null),
  ('uc_it7_es_d2',     'ucw', 'Esc Dual 2',     'customer',   'uca',          'uca',          null),
  ('uc_it7_dem_sp',    'ucw', 'Demote Priv Sp', 'apprentice', 'ucl',          null,           (select today - 60 from uct)),
  ('uc_it7_dem_c',     'ucw', 'Demote Sp Cust', 'customer',   'uc_it7_dem_sp','uc_it7_dem_sp',null),
  ('uc_it7_t1_open_r', 'ucw', 'Open ReSp T1',   'apprentice', 'uca',          null,           (select today - 25 from uct)),
  ('uc_it7_mh_t1',     'ucw', 'MultiHop T1',    'apprentice', 'ucb',          null,           (select today - 18 from uct));

insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values
  ('uc_it7_dem_sp', 'ucw', 'private', 'edit', 'totals_only');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it7_es_d1', 'ucw', 'first_plan'),
  ('uc_it7_es_d2', 'ucw', 'first_plan'),
  ('uc_it7_dem_c', 'ucw', 'first_plan');

insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_it7_es_d1', 'ucw', 'first_sale'),
  ('uc_it7_es_d2', 'ucw', 'first_sale'),
  ('uc_it7_dem_c', 'ucw', 'first_sale');

insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-it7-cn-es1',  'ucw', 'uc_it7_es_d1', 'uca',          'SECRET ES1 NOTE'),
  ('uc-it7-cn-es2',  'ucw', 'uc_it7_es_d2', 'uca',          'SECRET ES2 NOTE'),
  ('uc-it7-cn-demc', 'ucw', 'uc_it7_dem_c', 'uc_it7_dem_sp','SECRET DEM-SP NOTE');

insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-it7-s-es1', 'ucw', 'uc_it7_es_d1', 'uca', 'ES1 Detailed Order', date '2026-12-05', 300, 100);

-- 13: Direct Contact -> Tier-1 promote blocked under contacts=private, sales=totals_only, and recruiting=view (closes It6-C1-1C)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it7_es_d1'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-it7-s-es1'$$)) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it7_es_d1'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'view', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it7_es_d1'$$),
  '42501:rows=0:rows=1:42501:rows=1:42501',
  'It6-D2 (It6-C1-1C): direct Contact -> Tier-1 promote blocked (42501) under contacts=private, sales=totals_only, or recruiting=view; private sales stay hidden');

-- 14: move_pipeline_card(registered) still works under contacts=private + recruiting=edit, while re-sponsor to ucl, ucb, or NULL ALL fail 42501 (Lena & Dee)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it7_es_d2', 'registered', 'uc-it7-mv-es2')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it7_es_d2'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucb' where id = 'uc_it7_es_d2'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = null  where id = 'uc_it7_es_d2'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set sponsor_id = 'ucd' where id = 'uc_it7_es_d2'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-it7-cn-es2'$$)),
  'rows=1:42501:42501:42501:42501:rows=0',
  'It6-D2 (It6-P1-1/R2-2): move_pipeline_card(registered) works under contacts=private + recruiting=edit, while Tier-1 re-sponsor to self/open/NULL fails 42501 for Lena & Dee');

-- 15: Demoting privacy-restricted Tier-1 downline (old.id) fails 42501 (closes It6-R2-2 Probe 2C demote-sponsor hijack)
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it7_dem_c', 'registered', 'uc-it7-mv-demc')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact' where id = 'uc_it7_dem_sp'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'contact' where id = 'uc_it7_dem_sp'$$) || ':' ||
  pg_temp.q($$select biz_class || ':' || sponsor_id from public.people where id = 'uc_it7_dem_c'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-it7-cn-demc'$$)),
  'rows=1:42501:42501:apprentice:uc_it7_dem_sp:rows=0',
  'It6-D2 (It6-R2-2 Probe 2C): returning privacy-restricted Tier-1 sponsor to Contacts fails 42501 (prevents people_after_demote hijack)');

-- 16: T1-open -> register -> re-sponsor -> T2-privacy-ON -> T3 direct demote (to ucl or uca) or re-sponsor away fails 42501
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it7_t1_race'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it7_t1_race'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucb' where id = 'uc_it7_t1_race'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-it7-cn-race'$$)),
  '42501:42501:42501:rows=0',
  'It6-D2: T1-open -> re-sponsor -> T2-privacy-ON -> T3 direct demote or re-sponsor fails 42501; private customer notes stay hidden');

-- 17: Direct demotion under privacy-restricted old.sponsor_id fails 42501 even keeping owner_id = old.sponsor_id; normal Tier-1 notes/ibo edit works
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it7_es_d2'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set notes = 'Team coaching note', biz_class = 'ibo' where id = 'uc_it7_es_d2'$$),
  '42501:rows=1',
  'It6-D2: direct demotion under privacy-restricted sponsor fails 42501 even keeping sponsor_id, while normal Tier-1 notes/ibo updates still succeed');

-- 18: Multi-hop Tier-1 ancestor privacy blocks upline Lena re-sponsoring open apprentice below restricted Alex, while Alex self-privacy allows Alex
select is(
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it7_mh_t1'$$) || ':' ||
  pg_temp.run_as(2, $$update public.people set sponsor_id = 'uca' where id = 'uc_it7_mh_t1'$$),
  '42501:rows=1',
  'It6-D2: intermediate restricted ancestor Alex blocks Lena re-sponsoring below Alex (42501), while Alex self-privacy allows Alex to manage own open downline');

-- 19: Legitimate open-privacy direct promote, Tier-1 re-sponsor, and Tier-1 demote still succeed
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it7_es_d1'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it7_t1_open_r'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'contact', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it7_t1_open_r'$$),
  'rows=1:rows=1:rows=1',
  'It6-D2: open-privacy direct promote, Tier-1 re-sponsor, and Tier-1 demote all still succeed');

-- ---------------------------------------------------------------------------
-- 13C. It6-D3: downline_ids() & sponsor_chain() privacy & cycle hardening
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it7_dl_c',  'ucw', 'DL Priv Cont',   'contact',  'uca',         'uca'),
  ('uc_it7_dl_p',  'ucw', 'DL Priv Prosp',  'prospect', 'uca',         'uca'),
  ('uc_it7_dl_bp', 'ucw', 'DL Bea Prosp',   'prospect', 'ucb',         'ucb'),
  ('uc_it7_sc_m',  'ucw', 'Hidden Mid PII', 'contact',  'uca',         'uca'),
  ('uc_it7_sc_p',  'ucw', 'Two Hop Leaf',   'prospect', 'uc_it7_sc_m', 'uc_it7_sc_m');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it7_sc_p', 'ucw', 'contact');

-- 20: downline_ids() hides all private contacts & prospects for Lena and Deputy Dee under private/private
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select pg_temp.run_as(3, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('ucb', 'ucw', 'private', 'private', 'totals_only')
  on conflict (person_id) do update set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only'$$);
select pg_temp.as_login(1);
select is(
  (select coalesce(string_agg(d.id, ',' order by d.id), '')
     from app_private.downline_ids('uca') d(id)
    where d.id in ('uca', 'ucb', 'uc_it7_dl_c', 'uc_it7_dl_p', 'uc_it7_dl_bp')) || '|' ||
  (select coalesce(string_agg(p.id, ',' order by p.id), '')
     from public.people p
    where p.id in ('uca', 'ucb', 'uc_it7_dl_c', 'uc_it7_dl_p', 'uc_it7_dl_bp')) || '|' ||
  (select pg_temp.run_as(4, $$select 1 from app_private.downline_ids('uca') d(id)
     where d.id in ('uc_it7_dl_c', 'uc_it7_dl_p', 'uc_it7_dl_bp')$$)),
  'uca,ucb|uca,ucb|rows=0',
  'It6-D3 (It6-C2-1): downline_ids() hides all private Contacts/Prospects for Lena & Dee while preserving Tier-1 traversal');

-- 21: downline_ids() shows recruiting-visible prospect & hides private contact under asymmetric privacy; cross-workspace=0; cycle-safe
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  (select coalesce(string_agg(d.id, ',' order by d.id), '')
     from app_private.downline_ids('uca') d(id)
    where d.id in ('uca', 'ucb', 'uc_it7_dl_c', 'uc_it7_dl_p', 'uc_it7_dl_bp')) || ':' ||
  (select count(*)::text from app_private.downline_ids('ucz1')) || ':' ||
  (select count(*)::text from app_private.downline_ids('uc_it7_t1_cyc1')),
  'uc_it7_dl_p,uca,ucb:0:0',
  'It6-D3: downline_ids() exposes only visible recruiting prospects under contacts=private/recruiting=edit, blocks cross-workspace, and handles cycles safely');

-- 22: sponsor_chain() omits hidden private intermediate Contact ID & PII name with dense 0-based depth (Lena & Dee)
select pg_temp.as_login(1);
select is(
  (select string_agg(person_id || ':' || depth::text || ':' || name, ' -> ' order by depth)
     from public.sponsor_chain('uc_it7_sc_p')) || '|' ||
  (select case when pg_temp.run_as(4, $$select 1 from public.sponsor_chain('uc_it7_sc_p') where person_id = 'uc_it7_sc_m' or name = 'Hidden Mid PII'$$) = 'rows=0'
               then 'NO_DEE_LEAK' else 'LEAKED' end),
  'ucl:0:Lena Leader -> uca:1:Alex Apprentice -> uc_it7_sc_p:2:Two Hop Leaf|NO_DEE_LEAK',
  'It6-D3 (It6-C2-2): sponsor_chain() omits hidden private intermediate ID & PII name with dense 0-based depth for Lena & Dee');

-- 23: sponsor_chain() 3-hop stale intermediate omits hidden uc_3h_c2 for governing owner Alex & upline Lena; open intermediate kept
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'edit',    recruiting_access = 'edit' where person_id = 'uca';
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uc_3h_dem';
select pg_temp.as_login(2);
select is(
  (select count(*)::text from public.sponsor_chain('uc_3h_c3') where person_id = 'uc_3h_c2') || ':' ||
  (select string_agg(depth::text, ',' order by depth) from public.sponsor_chain('uc_3h_c3')) || ':' ||
  (select case when pg_temp.run_as(1, $$select 1 from public.sponsor_chain('uc_3h_c3') where person_id = 'uc_3h_c2'$$) = 'rows=0'
               then 'NO_LENA_LEAK' else 'LEAKED' end) || ':' ||
  (select case when pg_temp.run_as(1, $$select 1 from public.sponsor_chain('uc_it7_sc_p') where person_id = 'uc_it7_sc_m'$$) = 'rows=1'
               then 'OPEN_KEPT' else 'MISSING' end),
  '0:0,1,2,3:NO_LENA_LEAK:OPEN_KEPT',
  'It6-D3: sponsor_chain() omits hidden 3-hop intermediate uc_3h_c2 with dense depths for Alex & Lena while preserving open intermediates');

-- 24: sponsor_chain() blocks crossline/cross-workspace; anon denied 42501 on BOTH downline_ids & sponsor_chain
select pg_temp.as_login(5);
select is(
  (select count(*)::text from public.sponsor_chain('uc_it7_sc_p')) || ':' ||
  (select count(*)::text from public.sponsor_chain('ucz1')) || ':' ||
  (select pg_temp.try($$select * from app_private.downline_ids('uca')$$)
     from (select set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) a1) || ':' ||
  (select pg_temp.try($$select * from public.sponsor_chain('uca')$$)
     from (select set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) a2),
  '0:0:42501:42501',
  'It6-D3: sponsor_chain() returns 0 rows for crossline/cross-workspace and anon is denied 42501 on downline_ids & sponsor_chain');

-- 25: Catalog locks for downline_ids & sponsor_chain
select pg_temp.as_postgres();
select is(
  (select string_agg(
            p.proname || ':' || p.prosecdef::text || ':' ||
            coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
            has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
            has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
            has_function_privilege('authenticated', p.oid, 'execute')::text,
            '|' order by p.proname)
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where (n.nspname, p.proname) in (('app_private', 'downline_ids'), ('public', 'sponsor_chain'))) || '|' ||
  (to_regprocedure('public.downline_ids(text)') is null)::text,
  'downline_ids:true:search_path="":false:false:true|sponsor_chain:true:search_path="":false:false:true|true',
  'It6-D3: downline_ids stays private; both scoped helpers retain empty search_path and deny anonymous execute');

-- ---------------------------------------------------------------------------
-- 13D. It6-D4: Reverse-asymmetry recruiting-track write guards in people_guard()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it7_rv_c',  'ucw', 'Rev Pure Cont', 'contact',  'uca',         'uca'),
  ('uc_it7_rv_k',  'ucw', 'Rev Pure Cust', 'customer', 'uca',         'uca'),
  ('uc_it7_rv_p',  'ucw', 'Rev Cardl Prs', 'prospect', 'uca',         'uca'),
  ('uc_it7_rv_m',  'ucw', 'Rev 2H Mid',    'contact',  'uca',         'uca'),
  ('uc_it7_rv_2c', 'ucw', 'Rev 2H Cont',   'contact',  'uc_it7_rv_m', 'uc_it7_rv_m'),
  ('uc_it7_rv_2p', 'ucw', 'Rev 2H Prosp',  'prospect', 'uc_it7_rv_m', 'uc_it7_rv_m');

-- 26: INSERT 'prospect' blocked (42501) under contacts=edit, recruiting=private/view for Lena & Dee; INSERT 'contact' & owner INSERT 'prospect' succeed
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values ('uc_it7_ins_p1', 'ucw', 'Blk Prosp', 'prospect', 'uca', 'uca')$$) || ':' ||
  pg_temp.try_as(4, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values ('uc_it7_ins_p2', 'ucw', 'Blk Dee P', 'prospect', 'uca', 'uca')$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set recruiting_access = 'view' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values ('uc_it7_ins_p3', 'ucw', 'Blk Vw P',  'prospect', 'uca', 'uca')$$) || ':' ||
  pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values ('uc_it7_ins_c1', 'ucw', 'Ok Cont',   'contact',  'uca', 'uca')$$) || ':' ||
  pg_temp.run_as(2, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values ('uc_it7_ins_own','ucw', 'Owner Prs', 'prospect', 'uca', 'uca')$$),
  '42501:42501:rows=1:42501:rows=1:rows=1',
  'It6-D4 (It6-C2-3): INSERT prospect blocked (42501) under recruiting=private/view for Lena & Dee, while contact INSERT & owner prospect INSERT succeed');

-- 27: UPDATE contact->prospect, customer->prospect, prospect->contact, prospect->customer blocked (42501) under contacts=edit, recruiting=private
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect' where id = 'uc_it7_rv_c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect' where id = 'uc_it7_rv_k'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact'  where id = 'uc_it7_rv_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_it7_rv_p'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'contact'  where id = 'uc_it7_rv_p'$$),
  '42501:42501:42501:42501:42501',
  'It6-D4 (It6-C2-3/C1-3): toggling biz_class to/from prospect fails 42501 under contacts=edit, recruiting=private for Lena & Dee');

-- 28: Same under recruiting=view AND 2-hop Contact chain
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'view', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect' where id = 'uc_it7_rv_c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_it7_rv_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect' where id = 'uc_it7_rv_2c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact'  where id = 'uc_it7_rv_2p'$$),
  '42501:42501:42501:42501',
  'It6-D4: toggling biz_class to/from prospect fails 42501 under recruiting=view on both 1-hop and 2-hop Contacts');

-- 29: Non-recruiting Contact edits (notes, phone, contact<->customer) still work under contacts=edit, recruiting=private,
--     while archiving/restoring is unconditionally blocked 42501 (It8-D5 zero-oracle symmetric archive)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$update public.people set notes = 'Edited ok', phone = '555-7700', biz_class = 'customer' where id = 'uc_it7_rv_c'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'contact' where id = 'uc_it7_rv_c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_it7_rv_c'$$),
  'rows=1:rows=1:42501',
  'It6-D4/It8-D5: notes, phone, and contact<->customer succeed under contacts=edit + recruiting=private while archiving fails 42501');

-- 30: Under open recruiting=edit, INSERT prospect & contact<->prospect succeed; under contacts=private/recruiting=edit,
--     upline prospect->customer fails 42501 (It9-D6) while recruiting/shared notes on active-card prospect stay editable
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values ('uc_it7_ins_ok', 'ucw', 'Open Prosp', 'prospect', 'uca', 'uca')$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'prospect' where id = 'uc_it7_rv_c'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'contact'  where id = 'uc_it7_rv_c'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_it7_sc_p'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set notes = 'Still rec editable' where id = 'uc_it7_sc_p'$$),
  'rows=1:rows=1:rows=1:rows=1:42501:rows=1',
  'It6-D4/It9-D6: open recruiting=edit allows prospect INSERT/toggle; contacts=private blocks customer-track biz_class toggle (42501) while keeping shared notes editable');

-- ---------------------------------------------------------------------------
-- 13E. It6-D5: can_edit_contact() hidden private Contact oracle & service_role fail-closed
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca';

-- 31: Hidden private Contact existence oracle closed (Lena & Dee get identical strict false vs nonexistent ID)
select pg_temp.as_login(1);
select is(
  coalesce(public.can_edit_contact('uc_it7_sc_m', null, 'prospect')::text, 'NULL') || ':' ||
  coalesce(public.can_edit_contact('uc_it7_sc_m', 'any_fake', 'prospect')::text, 'NULL') || ':' ||
  coalesce(public.can_edit_contact('uc_it7_rv_k', 'any_fake', 'prospect')::text, 'NULL') || ':' ||
  coalesce(public.can_edit_contact('no_such_id',  'any_fake', 'prospect')::text, 'NULL') || ':' ||
  (select pg_temp.run_as(4, $$select 1 where public.can_edit_contact('uc_it7_sc_m', null, 'prospect') or public.can_edit_contact('uc_it7_rv_k', 'any_fake', 'prospect')$$)),
  'false:false:false:false:rows=0',
  'It6-D5 (It6-C1-2): can_edit_contact(hidden_private_contact, null|fake, prospect) returns strict false (zero existence oracle for Lena & Dee)');

-- 32: 2-ID guess against hidden private Contact + hidden non-recruiting child returns false, while real visible 2-hop recruiting Contact returns true
select pg_temp.as_login(1);
select is(
  coalesce(public.can_edit_contact('uc_it7_rv_m', 'uc_it7_rv_2c', 'prospect')::text, 'NULL') || ':' ||
  coalesce(public.can_edit_contact('uc_it7_sc_m', 'uc_it7_sc_p',  'customer')::text, 'NULL') || ':' ||
  coalesce(public.can_edit_contact('uc_it7_sc_m', 'uc_it7_sc_p',  'prospect')::text, 'NULL'),
  'false:true:true',
  'It6-D5: hidden non-recruiting 2-hop child returns false even on 2-ID guess, while real visible 2-hop recruiting card remains editable');

-- 33: service_role returns strict non-null false on can_edit_contact (uniform with can_delete_contact/can_delete_team_member/board_card_access/sales_customer_access)
select pg_temp.as_postgres();
select set_config('role', 'service_role', true);
select set_config('request.jwt.claims', '', true);
select is(
  coalesce(public.can_edit_contact('uca', 'uc_k1', 'customer')::text, 'NULL') || ':' ||
  coalesce(public.can_edit_contact('uca', null, 'prospect')::text, 'NULL') || ':' ||
  coalesce(public.can_edit_contact(null, null, null)::text, 'NULL'),
  'false:false:false',
  'It6-D5: service_role receives strict non-null false from can_edit_contact (uniform fail-closed semantics)');

-- 34: can_edit_contact catalog lock & anon denied 42501
select pg_temp.as_postgres();
select is(
  (select p.prosecdef::text || ':' ||
          coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
          has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
          has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
          has_function_privilege('authenticated', p.oid, 'execute')::text
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname = 'can_edit_contact') || ':' ||
  (select pg_temp.try($$select public.can_edit_contact('uca', 'uc_k1', 'customer')$$)
     from (select set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) a),
  'true:search_path="":false:false:true:42501',
  'It6-D5: can_edit_contact is SECURITY DEFINER with empty search_path, granted ONLY to authenticated, and refuses anon (42501)');

-- ===========================================================================
-- SECTION 14: Iteration 8 Hardening Regressions (It7-D1..It7-D8)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 14A. It7-D1: Post-registration customer sales protection & PV forgery guard
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it8_a1',   'ucw', 'SalesPriv 1H',  'customer', 'uca',        'uca'),
  ('uc_it8_a2',   'ucw', 'SalesView 1H',  'customer', 'uca',        'uca'),
  ('uc_it8_2hm',  'ucw', 'Sales2H Mid',   'customer', 'uca',        'uca'),
  ('uc_it8_2hl',  'ucw', 'Sales2H Leaf',  'customer', 'uc_it8_2hm', 'uc_it8_2hm'),
  ('uc_it8_tot',  'ucw', 'TotalsOnlyReg', 'customer', 'uca',        'uca');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it8_a1',  'ucw', 'first_plan'),
  ('uc_it8_a2',  'ucw', 'first_plan'),
  ('uc_it8_2hl', 'ucw', 'first_plan'),
  ('uc_it8_tot', 'ucw', 'first_plan');

insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-it8-s-a1',   'ucw', 'uc_it8_a1',  'uca', 'Priv Reg Pack',  date '2026-10-01', 600, 200),
  ('uc-it8-s-a2',   'ucw', 'uc_it8_a2',  'uca', 'View Reg Pack',  date '2026-10-02', 450, 150),
  ('uc-it8-s-2hl',  'ucw', 'uc_it8_2hl', 'uca', 'TwoHop Reg Kit', date '2026-10-03', 300, 100),
  ('uc-it8-s-pers', 'ucw', 'uca',        'uca', 'Alex Personal',  date '2026-10-04', 180,  60),
  ('uc-it8-s-tot',  'ucw', 'uc_it8_tot', 'uca', 'Base Totals',    date '2026-01-05', 900, 300);

-- 1: 1-hop move_pipeline_card('registered') under contacts=private, recruiting=edit, sales=detailed
--    keeps pre-registration customer sales hidden & non-editable/non-deletable for Lena while Alex retains full access
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it8_a1', 'registered', 'uc-it8-mv-a1')$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-it8-s-a1'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 1 where id = 'uc-it8-s-a1'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-it8-s-a1'$$) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.sales where id = 'uc-it8-s-a1'$$)) || ':' ||
  pg_temp.q($$select count(*)::text || ':' || pv::numeric(10,2)::text from public.sales where id = 'uc-it8-s-a1' group by pv$$),
  'rows=1:rows=0:rows=0:rows=0:rows=1:1:200.00',
  'It7-D1 (ATTACK-A1): move_pipeline_card(registered) under contacts=private keeps pre-reg customer sales hidden & unwritable for Lena');

-- 2: Deputy Dee blocked under contacts=private AND Lena blocked from UPDATE/DELETE under contacts=view (while SELECT allowed under view)
select is(
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-it8-s-a1'$$)) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id = 'uc-it8-s-a1'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it8_a2', 'registered', 'uc-it8-mv-a2')$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-it8-s-a2'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 1 where id = 'uc-it8-s-a2'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-it8-s-a2'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.sales where id = 'uc-it8-s-a2'$$),
  'rows=0:rows=0:rows=1:rows=1:rows=1:rows=0:rows=0:1',
  'It7-D1 (ATTACK-A2/A3): Deputy Dee blocked under contacts=private and Lena blocked from editing/deleting pre-reg customer sales under contacts=view');

-- 3: 2-hop pre-reg customer sales stay hidden & non-deletable after move_pipeline_card(registered) under contacts=private
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it8_2hl', 'registered', 'uc-it8-mv-2hl')$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-it8-s-2hl'$$)) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-it8-s-2hl'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.sales where id = 'uc-it8-s-2hl'$$),
  'rows=1:rows=0:rows=0:1',
  'It7-D1 (ATTACK-A5): 2-hop pre-reg customer sales stay hidden & non-deletable after move_pipeline_card(registered)');

-- 4: Personal orders (person_id = customer_id) stay readable & editable under contacts=private + sales=detailed
select is(
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-it8-s-pers'$$)) || ':' ||
  pg_temp.try_as(1, $$update public.sales set pv = 65 where id = 'uc-it8-s-pers'$$),
  'rows=1:rows=1',
  'It7-D1: personal orders (person_id = customer_id) remain readable and editable under contacts=private + sales=detailed');

-- 5: ATTACK-A4 forged-PV registration undo refused (even with backdated created_at) so totals_only PV never inflates
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it8_tot', 'registered', 'uc-it8-mv-tot')$$) || ':' ||
  pg_temp.run_as(1, $$insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv, created_at)
    values ('uc-it8-s-forge', 'ucw', 'uc_it8_tot', 'uc_it8_tot', 'Forged PV', date '2026-01-06', 1500, 500, now() - interval '10 days')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it8-mv-tot'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'uc_it8_tot'$$) || ':' ||
  (select total_pv::numeric(10,2)::text from public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-01'),
  'rows=1:rows=1:rows=0:apprentice:300.00',
  'It7-D1/D3 (ATTACK-A4): registration undo refused after personal sale (even backdated created_at); Alex totals_only PV stays 300.00');

-- ---------------------------------------------------------------------------
-- 14B. It7-D2: Destination-owner privacy validation in people_guard() & can_assign_contact_owner()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_it8_own_p',  'ucw', 'Lena Own Prosp',  'prospect',   'ucl', 'ucl', null),
  ('uc_it8_own_c',  'ucw', 'Lena Own Card',   'contact',    'ucl', 'ucl', null),
  ('uc_it8_own_k',  'ucw', 'Lena Pure Cont',  'contact',    'ucl', 'ucl', null),
  ('uc_it8_b_p',    'ucw', 'Bea Open Prosp',  'prospect',   'ucb', 'ucb', null),
  ('uc_it8_b_c',    'ucw', 'Bea Open Cont',   'contact',    'ucb', 'ucb', null),
  ('uc_it8_t1_dm',  'ucw', 'Lena Open T1',    'apprentice', 'ucl', null,  (select today - 20 from uct)),
  ('uc_it8_fwd_k',  'ucw', 'Fwd Dual Cust',   'customer',   'ucl', 'ucl', null),
  ('uc_it8_fwd_pc', 'ucw', 'Fwd Prosp Card',  'prospect',   'ucl', 'ucl', null),
  ('uc_it8_fwd_ps', 'ucw', 'Fwd Prosp Sale',  'prospect',   'ucl', 'ucl', null),
  ('uc_it8_fwd_ok', 'ucw', 'Fwd Pure Prosp',  'prospect',   'ucl', 'ucl', null),
  ('uc_it8_ora_cr', 'ucw', 'Ora Cont WCard',  'contact',    'uca', 'uca', null),
  ('uc_it8_ora_cn', 'ucw', 'Ora Cont NoCrd',  'contact',    'uca', 'uca', null),
  ('uc_it8_ora_pc', 'ucw', 'Ora Prsp WCard',  'prospect',   'uca', 'uca', null),
  ('uc_it8_ora_pn', 'ucw', 'Ora Prsp NoCrd',  'prospect',   'uca', 'uca', null);

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it8_own_p',  'ucw', 'first_meeting'),
  ('uc_it8_own_c',  'ucw', 'contact'),
  ('uc_it8_fwd_k',  'ucw', 'contact'),
  ('uc_it8_ora_cr', 'ucw', 'contact');

insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_it8_fwd_k',  'ucw', 'first_sale'),
  ('uc_it8_fwd_pc', 'ucw', 'first_meeting'),
  ('uc_it8_ora_pc', 'ucw', 'first_meeting');

insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-it8-s-fwd', 'ucw', 'uc_it8_fwd_ps', 'ucl', 'Fwd Sale', date '2026-10-10', 90, 30);

-- 6: All 5 reverse-asymmetry recruiting injection paths fail 42501 under Alex(contacts=edit, recruiting=private)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_own_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_b_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_b_c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_t1_dm'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_own_c'$$),
  '42501:42501:42501:42501:42501',
  'It7-D2 (It7-R2-1/C1-2): all 5 reverse-asymmetry recruiting injection paths (self/open/toggle+reown/demote/active-card) fail 42501');

-- 7: Same under recruiting=view and Deputy Dee; transferring a pure cardless contact to uca still succeeds
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'view', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_own_p'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_own_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_own_k'$$),
  '42501:42501:rows=1',
  'It7-D2: recruiting=view blocks prospect transfer for Lena & Dee while pure cardless contact transfer succeeds');

-- 8: Forward asymmetry (Alex: contacts=private & view, recruiting=edit) blocks customer/customer_cards/sales transfer (Probe H / ATTACK-B2)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_fwd_k'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_fwd_pc'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_fwd_ps'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_fwd_pc'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it8_fwd_ok'$$),
  '42501:42501:42501:rows=1:42501:rows=1',
  'It7-D2 (Probe H / ATTACK-B2): forward asymmetry blocks transferring customer/customer_cards/sales onto uca while pure cardless prospect succeeds');

-- 9: Multi-hop Tier-1 ancestor restriction above v_new_owner (Lena -> restricted Alex -> open Bea) blocks transfer onto ucb
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucb', sponsor_id = 'ucb' where id = 'uc_it8_own_p'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucb', sponsor_id = 'ucb' where id = 'uc_it8_fwd_k'$$),
  '42501:rows=1:42501',
  'It7-D2: restricted intermediate Tier-1 ancestor Alex blocks Lena transferring prospect/customer onto open Bea');

-- 10a: can_assign_contact_owner() zero hidden pipeline_cards oracle under contacts=edit, recruiting=private
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  public.can_assign_contact_owner('uc_it8_ora_cr', 'contact', 'uca')::text || ':' ||
  public.can_assign_contact_owner('uc_it8_ora_cn', 'contact', 'uca')::text,
  'false:false',
  'It7-D2: can_assign_contact_owner() has zero hidden pipeline_cards existence oracle under contacts=edit, recruiting=private');

-- 10b: can_assign_contact_owner() zero hidden customer_cards & hidden-owner existence oracle under contacts=private, recruiting=edit
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  public.can_assign_contact_owner('uc_it8_ora_pc', 'prospect', 'uca')::text || ':' ||
  public.can_assign_contact_owner('uc_it8_ora_pn', 'prospect', 'uca')::text || ':' ||
  public.can_assign_contact_owner('uc_it8_own_k',  'contact',  'uc_it4_mid')::text || ':' ||
  public.can_assign_contact_owner('uc_it8_own_k',  'contact',  'no_such_owner')::text,
  'false:false:false:false',
  'It7-D2: can_assign_contact_owner() has zero hidden customer_cards or hidden-owner existence oracle under contacts=private, recruiting=edit');

-- 11: can_assign_contact_owner() NULL, role, cross-workspace, service_role -> strict non-null false; anon -> 42501
select pg_temp.as_login(1);
select is(
  coalesce(public.can_assign_contact_owner(null, 'contact', 'uca')::text, 'NULL') || ':' ||
  coalesce(public.can_assign_contact_owner('ucl', 'contact', 'uca')::text, 'NULL') || ':' ||
  coalesce(public.can_assign_contact_owner('uc_it8_own_k', 'contact', 'ucz1')::text, 'NULL') || ':' ||
  (select coalesce(public.can_assign_contact_owner('uc_it8_own_k', 'contact', 'uca')::text, 'NULL')
     from (select pg_temp.as_login(5)) x) || ':' ||
  (select coalesce(public.can_assign_contact_owner('uc_it8_own_k', 'contact', 'uca')::text, 'NULL')
     from (select pg_temp.as_login(6)) c) || ':' ||
  (select coalesce(public.can_assign_contact_owner('uc_it8_own_k', 'contact', 'uca')::text, 'NULL')
     from (select pg_temp.as_postgres(), set_config('role', 'service_role', true), set_config('request.jwt.claims', '', true)) s) || ':' ||
  (select pg_temp.try($$select public.can_assign_contact_owner('uc_it8_own_k', 'contact', 'uca')$$)
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) a),
  'false:false:false:false:false:false:42501',
  'It7-D2: can_assign_contact_owner() fails closed on NULL/self/cross-workspace/crossline/candidate/service_role and refuses anon (42501)');

-- 12: can_assign_contact_owner() catalog lock
select pg_temp.as_postgres();
select is(
  (select p.prosecdef::text || ':' ||
          coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
          has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
          has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
          has_function_privilege('authenticated', p.oid, 'execute')::text
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname = 'can_assign_contact_owner'),
  'true:search_path="":false:false:true',
  'It7-D2: can_assign_contact_owner() is SECURITY DEFINER with empty search_path and granted ONLY to authenticated');

-- ---------------------------------------------------------------------------
-- 14C. It7-D3: can_undo_pipeline_move() & registration undo privacy guards
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it8_u1', 'ucw', 'Undo Priv Self', 'prospect', 'uca', 'uca'),
  ('uc_it8_u2', 'ucw', 'Undo Priv Sp',   'prospect', 'uca', 'uca'),
  ('uc_it8_u3', 'ucw', 'Undo Priv Anc',  'prospect', 'ucb', 'ucb'),
  ('uc_it8_u4', 'ucw', 'Undo CPriv OK',  'prospect', 'uca', 'uca');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it8_u1', 'ucw', 'first_plan'),
  ('uc_it8_u2', 'ucw', 'first_plan'),
  ('uc_it8_u3', 'ucw', 'first_plan'),
  ('uc_it8_u4', 'ucw', 'first_plan');

-- 13: ATTACK-C1 / It7-C2-2: newly registered Tier-1 sets own upline_privacy & sponsors a child -> registration undo refused (rows=0), child stays under target
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it8_u1', 'registered', 'uc-it8-mv-u1')$$);
select pg_temp.as_postgres();
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('uc_it8_u1', 'ucw', 'private', 'private', 'totals_only');
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, business_start_date)
values ('uc_it8_u1_kid', 'ucw', 'Undo Target Kid', 'apprentice', 'uc_it8_u1', (select today from uct));
select is(
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it8-mv-u1'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'uc_it8_u1'$$) || ':' ||
  pg_temp.q($$select sponsor_id from public.people where id = 'uc_it8_u1_kid'$$),
  'rows=0:apprentice:uc_it8_u1',
  'It7-D3 (ATTACK-C1/It7-C2-2): registration undo refused (rows=0) when newly registered target sets own upline_privacy; child stays under target');

-- 14: ATTACK-C2: sponsor turns recruiting=private and recruiting=view ON post-registration -> undo refused (rows=0)
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it8_u2', 'registered', 'uc-it8-mv-u2')$$);
select is(
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it8-mv-u2'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'view' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it8-mv-u2'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'uc_it8_u2'$$),
  'rows=1:rows=0:rows=1:rows=0:apprentice',
  'It7-D3 (ATTACK-C2): registration undo refused (rows=0) after sponsor enables recruiting=private or recruiting=view');

-- 15: Multi-hop ancestor recruiting=private blocks undo; contacts=private + recruiting=edit (open target, no sales) still allows undo
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it8_u3', 'registered', 'uc-it8-mv-u3')$$);
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it8-mv-u3'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it8_u4', 'registered', 'uc-it8-mv-u4')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it8-mv-u4'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'uc_it8_u4'$$),
  'rows=0:rows=1:rows=1:rows=1:prospect',
  'It7-D3: multi-hop recruiting=private blocks undo while contacts=private + recruiting=edit preserves legitimate undo');

-- 16: can_undo_pipeline_move() NULL, nonexistent, another caller, candidate, service_role -> strict non-null false; anon -> 42501
select pg_temp.as_login(1);
select is(
  coalesce(public.can_undo_pipeline_move(null)::text, 'NULL') || ':' ||
  coalesce(public.can_undo_pipeline_move('no_such_mv')::text, 'NULL') || ':' ||
  (select coalesce(public.can_undo_pipeline_move('uc-it8-mv-u2')::text, 'NULL')
     from (select pg_temp.as_login(2)) a) || ':' ||
  (select coalesce(public.can_undo_pipeline_move('uc-it8-mv-u2')::text, 'NULL')
     from (select pg_temp.as_login(6)) c) || ':' ||
  (select coalesce(public.can_undo_pipeline_move('uc-it8-mv-u2')::text, 'NULL')
     from (select pg_temp.as_postgres(), set_config('role', 'service_role', true), set_config('request.jwt.claims', '', true)) s) || ':' ||
  (select pg_temp.try($$select public.can_undo_pipeline_move('uc-it8-mv-u2')$$)
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an),
  'false:false:false:false:false:42501',
  'It7-D3: can_undo_pipeline_move() fails closed on NULL/nonexistent/other-caller/candidate/service_role and refuses anon (42501)');

-- 17: can_undo_pipeline_move() catalog lock
select pg_temp.as_postgres();
select is(
  (select p.prosecdef::text || ':' ||
          coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
          has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
          has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
          has_function_privilege('authenticated', p.oid, 'execute')::text
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname = 'can_undo_pipeline_move'),
  'true:search_path="":false:false:true',
  'It7-D3: can_undo_pipeline_move() is SECURITY DEFINER with empty search_path and granted ONLY to authenticated');

-- ---------------------------------------------------------------------------
-- 14D. It7-D4: public.activity cross-board stepcancel-* PII filter
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it8_act_d', 'ucw', 'Act Dual', 'customer', 'uca', 'uca');
insert into public.pipeline_cards (person_id, workspace_id, column_id) values ('uc_it8_act_d', 'ucw', 'first_meeting');
insert into public.customer_cards (entry_id, workspace_id, column_id)  values ('uc_it8_act_d', 'ucw', 'first_meeting');

select pg_temp.run_as(2, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, reason_text, cancelled_by) values
  ('uc-it8-scr', 'ucw', 'recruiting', 'uc_it8_act_d', 'uca', 'first_meeting', 'other', 'SECRET REC CANCEL PII',  'uca'),
  ('uc-it8-scc', 'ucw', 'customer',   'uc_it8_act_d', 'uca', 'first_meeting', 'other', 'SECRET CUST CANCEL PII', 'uca')$$);

-- 18: Under contacts=edit, recruiting=private: Lena & Dee see customer cancel (1) and 0 recruiting cancel; Alex sees both (2)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);
select is(
  (select pg_temp.run_as(1, $$select 1 from public.activity where id = 'stepcancel-uc-it8-scr'$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.activity where id = 'stepcancel-uc-it8-scr'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.activity where id = 'stepcancel-uc-it8-scc'$$)) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.activity where id in ('stepcancel-uc-it8-scr', 'stepcancel-uc-it8-scc')$$)),
  'rows=0:rows=0:rows=1:rows=2',
  'It7-D4 (It7-C2-1): public.activity hides private recruiting stepcancel PII from Lena & Dee while showing open customer cancel & owner rows');

-- 19: Under contacts=private, recruiting=edit: Lena & Dee see recruiting cancel (1) and 0 customer cancel; Alex sees both (2)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  (select pg_temp.run_as(1, $$select 1 from public.activity where id = 'stepcancel-uc-it8-scc'$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.activity where id = 'stepcancel-uc-it8-scc'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.activity where id = 'stepcancel-uc-it8-scr'$$)) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.activity where id in ('stepcancel-uc-it8-scr', 'stepcancel-uc-it8-scc')$$)),
  'rows=0:rows=0:rows=1:rows=2',
  'It7-D4 (It7-C2-1): public.activity hides private customer stepcancel PII from Lena & Dee while showing open recruiting cancel & owner rows');

-- 20: Forged client INSERT into public.activity with hidden board meta fails 42501
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary, meta)
    values ('uc-it8-act-forge', 'ucw', 'Lena', 'ucl', 'person', 'uc_it8_act_d', 'uc_it8_act_d', 'note', 'Forged', '{"board":"recruiting"}'::jsonb)$$),
  '42501',
  'It7-D4: forged client activity INSERT targeting hidden board fails 42501');

-- ---------------------------------------------------------------------------
-- 14E. It7-D5: public.invites, can_invite_person() & invites_for_person()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it8_inv_c', 'ucw', 'Bea Plain Cont',  'contact',  'ucb', 'ucb'),
  ('uc_it8_inv_p', 'ucw', 'Bea Priv Prosp',  'prospect', 'ucb', 'ucb');

-- 21: Under Bea(private/private): Leader Lena & Deputy Dee see 0 invite rows and cannot withdraw Bea's prospect invite
select pg_temp.run_as(3, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'ucb'$$);
select pg_temp.run_as(3, $$insert into public.invites (person_id, email) values ('uc_it8_inv_p', 'secret-bea-p@uc.test')$$);
select is(
  (select pg_temp.run_as(1, $$select 1 from public.invites where person_id = 'uc_it8_inv_p'$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.invites where person_id = 'uc_it8_inv_p'$$)) || ':' ||
  pg_temp.run_as(1, $$delete from public.invites where person_id = 'uc_it8_inv_p'$$) || ':' ||
  (select pg_temp.run_as(3, $$select 1 from public.invites where person_id = 'uc_it8_inv_p'$$)),
  'rows=0:rows=0:rows=0:rows=1',
  'It7-D5 (It7-C2-3): Leader Lena & Deputy Dee cannot read or withdraw private prospect invites; owner Bea sees own invite');

-- 22: Under Bea(view/private) & Bea(edit/view): can_invite_person returns false for 'contact' & 'prospect'; hijack INSERT raises 42501 (zero 23514 oracle on 'contact')
select pg_temp.run_as(3, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'private' where person_id = 'ucb'$$);
select pg_temp.as_login(2);
select is(
  public.can_invite_person('uc_it8_inv_c')::text || ':' ||
  public.can_invite_person('uc_it8_inv_p')::text || ':' ||
  pg_temp.try_as(2, $$insert into public.invites (person_id, email) values ('uc_it8_inv_p', 'hijack@uc.test')$$) || ':' ||
  pg_temp.try_as(2, $$insert into public.invites (person_id, email) values ('uc_it8_inv_c', 'probe@uc.test')$$) || ':' ||
  pg_temp.run_as(3, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'view' where person_id = 'ucb'$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.invites (person_id, email) values ('uc_it8_inv_p', 'leader-hijack@uc.test')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.invites where person_id = 'uc_it8_inv_p'$$),
  'false:false:42501:42501:rows=1:42501:rows=0',
  'It7-D5: can_invite_person rejects contact & private/view prospect, blocks hijack/withdraw, and returns uniform 42501 on contact (zero 23514 oracle)');

-- 23: Ordinary invite (person_id IS NULL, stage='prospect') honors upline_recruiting_access on INSERT, SELECT, and DELETE
select pg_temp.run_as(3, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'ucb'$$);
select pg_temp.run_as(3, $$insert into public.invites (sponsor_person_id, stage, name, email) values ('ucb', 'prospect', 'Bea Ord Prosp', 'ord@uc.test')$$);
select is(
  pg_temp.try_as(1, $$insert into public.invites (sponsor_person_id, stage, name, email) values ('ucb', 'prospect', 'Injected Ord', 'inj@uc.test')$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.invites where person_id is null and name = 'Bea Ord Prosp'$$)) || ':' ||
  pg_temp.run_as(1, $$delete from public.invites where person_id is null and name = 'Bea Ord Prosp'$$),
  '42501:rows=0:rows=0',
  'It7-D5: ordinary prospect invite honors upline_recruiting_access=private on Leader INSERT, SELECT, and DELETE');

-- 24: Open recruiting allows inviting prospect while still blocking 'contact'; NULL & service_role -> false; anon -> 42501
select pg_temp.run_as(3, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'ucb'$$);
select pg_temp.as_login(2);
select is(
  public.can_invite_person('uc_it8_inv_p')::text || ':' ||
  public.can_invite_person('uc_it8_inv_c')::text || ':' ||
  coalesce(public.can_invite_person(null)::text, 'NULL') || ':' ||
  (select coalesce(public.can_invite_person('uc_it8_inv_p')::text, 'NULL')
     from (select pg_temp.as_postgres(), set_config('role', 'service_role', true), set_config('request.jwt.claims', '', true)) s) || ':' ||
  (select pg_temp.try($$select public.can_invite_person('uc_it8_inv_p')$$)
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an),
  'true:false:false:false:42501',
  'It7-D5: open recruiting allows prospect invite, keeps contact false, fails closed for NULL/service_role, and refuses anon (42501)');

-- 25: Catalog locks for can_invite_person & invites_for_person
select pg_temp.as_postgres();
select is(
  (select string_agg(
            p.proname || ':' || p.prosecdef::text || ':' ||
            coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
            has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
            has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
            has_function_privilege('authenticated', p.oid, 'execute')::text,
            '|' order by p.proname)
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname in ('can_invite_person', 'invites_for_person')),
  'can_invite_person:true:search_path="":false:false:true|invites_for_person:true:search_path="":false:false:false',
  'It7-D5: can_invite_person (authenticated only) & invites_for_person (revoked from all) are SECURITY DEFINER with empty search_path');

-- ---------------------------------------------------------------------------
-- 14F. It7-D6: customer_person_counts() & pipeline_person_counts() under 'private'
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it8_cnt_c', 'ucw', 'Cnt Priv Cust',  'contact',  'uca', 'uca'),
  ('uc_it8_cnt_p', 'ucw', 'Cnt Priv Prosp', 'prospect', 'uca', 'uca');
select pg_temp.run_as(2, $$select public.move_customer_card('uc_it8_cnt_c', 'on_ditto')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_it8_cnt_p', 'first_plan')$$);

-- 26: Under Alex(private/private): Lena & Dee get 0 rows on BOTH RPCs; owner Alex still sees own counts
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uca'$$);
select is(
  (select pg_temp.run_as(1, $$select 1 from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))$$)),
  'rows=0:rows=0:rows=0:rows=0:rows=1:rows=1',
  'It7-D6 (It7-C2-4): customer_person_counts & pipeline_person_counts return 0 rows to Lena & Dee under private/private while Alex sees own counts');

-- 27: Asymmetric & view-only counts parity
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  (select pg_temp.run_as(1, $$select 1 from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))$$)),
  'rows=0:rows=1:rows=1:rows=1:rows=0:rows=1:rows=1:rows=1',
  'It7-D6: customer_person_counts & pipeline_person_counts enforce per-track private hiding while permitting view-only access');

-- 28: Explicit stat_shares still grants counts under private/private; service_role & candidate get 0; anon raises 42501
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uca'$$);
select pg_temp.as_postgres();
insert into public.stat_shares (workspace_id, owner_id, viewer_id) values ('ucw', 'uca', 'ucx') on conflict do nothing;
select is(
  (select pg_temp.run_as(5, $$select 1 from public.customer_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(5, $$select 1 from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(6, $$select 1 from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select count(*)::text from public.pipeline_person_counts(array['uca'], (select today from uct), (select today from uct))
     where (select set_config('role', 'service_role', true) is not null and set_config('request.jwt.claims', '', true) is not null)) || ':' ||
  (select pg_temp.try($$select * from public.pipeline_person_counts(array['uca'], current_date, current_date)$$)
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an),
  'rows=1:rows=1:rows=0:0:42501',
  'It7-D6: stat_shares still works under private/private; candidate & service_role get 0; anon refused (42501)');

-- 29: Catalog locks for customer_person_counts & pipeline_person_counts
select pg_temp.as_postgres();
select is(
  (select string_agg(
            p.proname || ':' || p.prosecdef::text || ':' ||
            coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
            has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
            has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
            has_function_privilege('authenticated', p.oid, 'execute')::text,
            '|' order by p.proname)
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname in ('customer_person_counts', 'pipeline_person_counts')),
  'customer_person_counts:true:search_path="":false:false:true|pipeline_person_counts:true:search_path="":false:false:true',
  'It7-D6: customer_person_counts & pipeline_person_counts are SECURITY DEFINER with empty search_path and granted ONLY to authenticated');

-- ---------------------------------------------------------------------------
-- 14G. It7-D7: Asymmetric archived_at guard & 7 CRM child tables view-only writes
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it8_arch_f', 'ucw', 'Arch Fwd Dual',  'customer', 'uca', 'uca'),
  ('uc_it8_arch_r', 'ucw', 'Arch Rev Prosp', 'prospect', 'uca', 'uca'),
  ('uc_it8_arch_c', 'ucw', 'Arch Pure Cont', 'contact',  'uca', 'uca'),
  ('uc_it8_vw_c',   'ucw', 'ViewOnly Cont',  'contact',  'uca', 'uca'),
  ('uc_it8_vw_p',   'ucw', 'ViewOnly Prosp', 'prospect', 'uca', 'uca');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it8_arch_f', 'ucw', 'first_meeting'),
  ('uc_it8_arch_r', 'ucw', 'first_meeting');
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id, created_by) values
  ('uc-it8-tk-rev', 'ucw', 'uc_it8_arch_r', 'Rev Arch Task', 'uca', 'uca');

-- 30: Forward asymmetric archive (contacts=private|view, recruiting=edit) blocked 42501 for Lena & Dee; Alex's active customer list stays 1
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_it8_arch_f'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set archived_at = now() where id = 'uc_it8_arch_f'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_it8_arch_f'$$) || ':' ||
  (select pg_temp.ids_from(public.agent_list_customers(true, 'Arch Fwd Dual'), 'customers', array['id'])
     from (select pg_temp.as_connector(2, 2)) c),
  '42501:42501:rows=1:42501:uc_it8_arch_f',
  'It7-D7 (ATTACK-D1): forward-asymmetry archive blocked (42501) under contacts=private|view for Lena & Dee; Alex customer list stays intact');

-- 31: Reverse asymmetric archive (contacts=edit, recruiting=private|view) blocked 42501 on BOTH prospect AND pure contact (It8-D5 zero oracle)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_it8_arch_r'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set archived_at = now() where id = 'uc_it8_arch_r'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'view' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_it8_arch_r'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_it8_arch_c'$$) || ':' ||
  (select pg_temp.ids_from(public.agent_list_prospects(50, 'Arch Rev Prosp'), 'prospects', array['id'])
     from (select pg_temp.as_connector(2, 2)) c),
  '42501:42501:rows=1:42501:42501:uc_it8_arch_r',
  'It7-D7/It8-D5: reverse-asymmetry archive blocked (42501) unconditionally on both prospect & contact (zero oracle) & Alex recruiting board stays intact');

-- 32: View-only INSERT blocked 42501 on ALL 7 CRM child tables under Alex(contacts=view, recruiting=view)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$insert into public.attendances (workspace_id, event_id, person_id, desire_to_attend) values ('ucw', 'uc_ev1', 'uc_it8_vw_c', 'yes')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.logistics (workspace_id, event_id, person_id, ticket, mode, carpool) values ('ucw', 'uc_ev1', 'uc_it8_vw_c', 'bought', 'drive', 'solo')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.learning (id, workspace_id, person_id, kind, title, amount, date) values ('uc-it8-lrn', 'ucw', 'uc_it8_vw_c', 'pages', 'Blocked', 5, current_date)$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.learning_goals (workspace_id, person_id, pages, podcasts, workshops) values ('ucw', 'uc_it8_vw_c', 10, 5, 1)$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.milestone_marks (workspace_id, person_id, code, reached_on, marked_by) values ('ucw', 'uc_it8_vw_p', 'first_sale', current_date, 'ucl')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.milestone_history (workspace_id, person_id, code, first_reached_on, last_met_on, recorded_by) values ('ucw', 'uc_it8_vw_p', 'first_sale', current_date, current_date, 'ucl')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary) values ('uc-it8-act-vw', 'ucw', 'Lena', 'ucl', 'person', 'uc_it8_vw_c', 'uc_it8_vw_c', 'note', 'Blocked')$$),
  '42501:42501:42501:42501:42501:42501:42501',
  'It7-D7 (It7-C2-6): INSERT blocked (42501) on all 7 CRM child tables for view-only Contacts/Prospects');

-- 33: Owner Alex writes all 7 tables under view/view; Lena can SELECT them but UPDATE/DELETE return rows=0
select pg_temp.run_as(2, $$insert into public.attendances (workspace_id, event_id, person_id, desire_to_attend) values ('ucw', 'uc_ev1', 'uc_it8_vw_c', 'yes')$$);
select pg_temp.run_as(2, $$insert into public.logistics (workspace_id, event_id, person_id, ticket, mode, carpool) values ('ucw', 'uc_ev1', 'uc_it8_vw_c', 'bought', 'drive', 'solo')$$);
select pg_temp.run_as(2, $$insert into public.learning (id, workspace_id, person_id, kind, title, amount, date) values ('uc-it8-lrn-own', 'ucw', 'uc_it8_vw_c', 'pages', 'Alex Own', 5, current_date)$$);
select pg_temp.run_as(2, $$insert into public.learning_goals (workspace_id, person_id, pages, podcasts, workshops) values ('ucw', 'uc_it8_vw_c', 10, 5, 1)$$);
select pg_temp.run_as(2, $$insert into public.milestone_marks (workspace_id, person_id, code, reached_on, marked_by) values ('ucw', 'uc_it8_vw_p', 'first_sale', current_date, 'uca')$$);
select pg_temp.run_as(2, $$insert into public.milestone_history (workspace_id, person_id, code, first_reached_on, last_met_on, recorded_by) values ('ucw', 'uc_it8_vw_p', 'first_sale', current_date, current_date, 'uca')$$);
select is(
  (select pg_temp.run_as(1, $$select 1 from public.attendances where person_id = 'uc_it8_vw_c'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.logistics where person_id = 'uc_it8_vw_c'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.learning where id = 'uc-it8-lrn-own'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.learning_goals where person_id = 'uc_it8_vw_c'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.milestone_marks where person_id = 'uc_it8_vw_p'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.milestone_history where person_id = 'uc_it8_vw_p'$$)) || '|' ||
  pg_temp.run_as(1, $$update public.attendances set desire_to_attend = 'no' where person_id = 'uc_it8_vw_c'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.logistics where person_id = 'uc_it8_vw_c'$$) || ':' ||
  pg_temp.run_as(1, $$update public.learning set amount = 99 where id = 'uc-it8-lrn-own'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.learning_goals where person_id = 'uc_it8_vw_c'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.milestone_marks where person_id = 'uc_it8_vw_p'$$) || ':' ||
  pg_temp.run_as(1, $$update public.milestone_history set last_met_on = current_date - 1 where person_id = 'uc_it8_vw_p'$$),
  'rows=1:rows=1:rows=1:rows=1:rows=1:rows=1|rows=0:rows=0:rows=0:rows=0:rows=0:rows=0',
  'It7-D7 (It7-C2-6): under view/view Lena can SELECT all CRM child tables while UPDATE/DELETE return rows=0');

-- 34: Candidate self-writes & upline Tier-1 writes on CRM child tables still succeed
select is(
  pg_temp.try_as(6, $$insert into public.attendances (workspace_id, event_id, person_id, desire_to_attend) values ('ucw', 'uc_ev1', 'ucc', 'yes')$$) || ':' ||
  pg_temp.try_as(6, $$insert into public.learning (id, workspace_id, person_id, kind, title, amount, date) values ('uc-it8-cal-lrn', 'ucw', 'ucc', 'pages', 'Self', 3, current_date)$$) || ':' ||
  pg_temp.try_as(6, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary) values ('uc-it8-cal-act', 'ucw', 'Cal', 'ucc', 'person', 'ucc', 'ucc', 'note', 'Self')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.attendances (workspace_id, event_id, person_id, desire_to_attend) values ('ucw', 'uc_ev1', 'uca', 'yes')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.milestone_marks (workspace_id, person_id, code, reached_on, marked_by) values ('ucw', 'uca', 'first_sale', current_date, 'ucl')$$),
  'rows=1:rows=1:rows=1:rows=1:rows=1',
  'It7-D7: candidate self-writes and upline Tier-1 writes on CRM child tables remain intact');

-- ---------------------------------------------------------------------------
-- 14H. It7-D8: Unified SECURITY DEFINER move_owners_all_editable() parity
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_it8_lmid',    'ucw', 'Leg2H Mid',      'contact',    'uca',         'uca',         null),
  ('uc_it8_lcal',    'ucw', 'Leg2H Leaf',     'prospect',   'uc_it8_lmid', 'uc_it8_lmid', null),
  ('uc_it8_lreg',    'ucw', 'Leg2H Reg T1',   'apprentice', 'ucl',         null,          (select today - 5 from uct)),
  ('uc_it8_cm_race', 'ucw', 'CM Race Cust',   'customer',   'uca',         'uca',         null),
  ('uc_it8_pm_race', 'ucw', 'PM NonReg Race', 'prospect',   'uca',         'uca',         null);

insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, from_column, to_column, milestone, moved_at, moved_by) values
  ('uc-it8-mv-lreg', 'ucw', 'uc_it8_lreg', 'uc_it8_lcal', 'first_plan', 'registered', 'registered', now() - interval '2 days', 'uca');

insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-it8-cn-cmrace', 'ucw', 'uc_it8_cm_race', 'uca', 'SECRET CM DIRECT-UPD NOTE');

-- 35: It7-R2-2: legacy 2-hop Contact pm.owner_id blocks BOTH can_delete_team_member (false) AND people_guard re-sponsor (42501)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.as_login(1);
select is(
  public.can_delete_team_member('uc_it8_lreg')::text || ':' ||
  public.move_owners_all_editable('uc_it8_lreg')::text || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucb' where id = 'uc_it8_lreg'$$),
  'false:false:42501',
  'It7-D8 (It7-R2-2): SECURITY DEFINER move_owners_all_editable traverses hidden 2-hop Contact pm.owner_id and blocks re-sponsor (42501)');

-- 36: It7-C1-5: T1-open direct-UPDATE promote (customer_moves.owner_id, zero pipeline_moves) -> re-sponsor -> T2 privacy ON -> T3 delete & demote blocked
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.run_as(2, $$select public.move_customer_card('uc_it8_cm_race', 'first_sale', 'uc-it8-cm-race')$$);
select is(
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it8_cm_race'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it8_cm_race'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$) || ':' ||
  (select public.can_delete_team_member('uc_it8_cm_race')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it8_cm_race'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_it8_cm_race'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it8_cm_race'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-it8-cn-cmrace'$$)),
  'rows=1:rows=1:rows=1:false:rows=0:rows=0:42501:rows=0',
  'It7-D8 (It7-C1-5): T1-open direct-UPDATE promote -> re-sponsor -> T2 privacy ON blocks T3 delete & demote via customer_moves.owner_id');

-- 37: Symmetric non-registered pipeline_moves T1-open direct-UPDATE race also blocked at T3
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_it8_pm_race', 'first_meeting', 'uc-it8-pm-race')$$);
select is(
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'uca' where id = 'uc_it8_pm_race'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it8_pm_race'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_it8_pm_race'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it8_pm_race'$$),
  'rows=1:rows=1:rows=1:rows=0:42501',
  'It7-D8: non-registered pipeline_moves owner_id blocks T3 delete & demote after T1-open direct-UPDATE promote + re-sponsor');

-- 38: move_owners_all_editable() NULL, self, Contact, deputy-leader, crossline, downline, candidate, cross-workspace, cycle, service_role -> strict false; anon -> 42501
select pg_temp.as_login(1);
select is(
  coalesce(public.move_owners_all_editable(null)::text, 'NULL') || ':' ||
  coalesce(public.move_owners_all_editable('ucl')::text, 'NULL') || ':' ||
  coalesce(public.move_owners_all_editable('uc_c1')::text, 'NULL') || ':' ||
  coalesce(public.move_owners_all_editable('ucz1')::text, 'NULL') || ':' ||
  coalesce(public.move_owners_all_editable('uc_it7_t1_cyc1')::text, 'NULL') || ':' ||
  (select coalesce(public.move_owners_all_editable('ucl')::text, 'NULL') from (select pg_temp.as_login(4)) d) || ':' ||
  (select coalesce(public.move_owners_all_editable('uca')::text, 'NULL') from (select pg_temp.as_login(5)) x) || ':' ||
  (select coalesce(public.move_owners_all_editable('uca')::text, 'NULL') from (select pg_temp.as_login(3)) b) || ':' ||
  (select coalesce(public.move_owners_all_editable('uca')::text, 'NULL') from (select pg_temp.as_login(6)) c) || ':' ||
  (select coalesce(public.move_owners_all_editable('uca')::text, 'NULL')
     from (select pg_temp.as_postgres(), set_config('role', 'service_role', true), set_config('request.jwt.claims', '', true)) s) || ':' ||
  (select pg_temp.try($$select public.move_owners_all_editable('uca')$$)
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an),
  'false:false:false:false:false:false:false:false:false:false:42501',
  'It7-D8: move_owners_all_editable() fails closed across NULL/self/Contact/cross-workspace/cycle/deputy-leader/crossline/downline/candidate/service_role and refuses anon');

-- 39: move_owners_all_editable() catalog lock
select pg_temp.as_postgres();
select is(
  (select p.prosecdef::text || ':' ||
          coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
          has_function_privilege('public',        p.oid, 'execute')::text || ':' ||
          has_function_privilege('anon',          p.oid, 'execute')::text || ':' ||
          has_function_privilege('authenticated', p.oid, 'execute')::text
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname = 'move_owners_all_editable'),
  'true:search_path="":false:false:true',
  'It7-D8: move_owners_all_editable() is SECURITY DEFINER with empty search_path and granted ONLY to authenticated');

-- ===========================================================================
-- SECTION 15: Iteration 9 Hardening Regressions (It8-D1..It8-D9)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 15A. It8-D1: can_undo_pipeline_move() 'ibo'-upgrade launder, child-attach
--      injection, and crossline mv.owner_id guards
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it9_lnd_l', 'ucw', 'Launder Lena',   'customer', 'uca', 'uca'),
  ('uc_it9_lnd_d', 'ucw', 'Launder Dee',    'customer', 'uca', 'uca'),
  ('uc_it9_ibo_p', 'ucw', 'IBO Own Priv',   'prospect', 'uca', 'uca'),
  ('uc_it9_ibo_s', 'ucw', 'IBO Sale Wipe',  'prospect', 'uca', 'uca'),
  ('uc_it9_troj',  'ucw', 'Trojan Child',   'customer', 'uca', 'uca'),
  ('uc_it9_xl',    'ucw', 'Crossline Undo', 'prospect', 'ucb', 'ucb');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it9_lnd_l', 'ucw', 'first_plan'),
  ('uc_it9_lnd_d', 'ucw', 'first_plan'),
  ('uc_it9_ibo_p', 'ucw', 'first_plan'),
  ('uc_it9_ibo_s', 'ucw', 'first_plan'),
  ('uc_it9_troj',  'ucw', 'first_plan'),
  ('uc_it9_xl',    'ucw', 'first_plan');

insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_it9_lnd_l', 'ucw', 'not_contacted'),
  ('uc_it9_lnd_d', 'ucw', 'not_contacted'),
  ('uc_it9_troj',  'ucw', 'first_sale');

insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-it9-cn-lndl', 'ucw', 'uc_it9_lnd_l', 'uca', 'SECRET IT9 LAUNDER NOTE LENA'),
  ('uc-it9-cn-lndd', 'ucw', 'uc_it9_lnd_d', 'uca', 'SECRET IT9 LAUNDER NOTE DEE');

-- 1: It8-C1-1 (Lena): 'ibo'-upgrade registration-move launder blocked; pipeline_cards stays registered, can_delete_team_member stays false, secret note stays 0
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it9_lnd_l', 'registered', 'uc-it9-mv-lndl')$$);
select pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_it9_lnd_l'$$);
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$update public.people set biz_class = 'ibo' where id = 'uc_it9_lnd_l'$$) || ':' ||
  (select public.can_undo_pipeline_move('uc-it9-mv-lndl')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it9-mv-lndl'$$) || ':' ||
  pg_temp.q($$select column_id from public.pipeline_cards where person_id = 'uc_it9_lnd_l'$$) || ':' ||
  (select public.can_delete_team_member('uc_it9_lnd_l')::text from (select pg_temp.as_login(1)) l2) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it9_lnd_l'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-it9-cn-lndl'$$)),
  'rows=1:false:rows=0:registered:false:42501:rows=0',
  'It8-D1 (It8-C1-1 Lena): ibo-upgrade registration-move launder blocked; move/card/can_delete_team_member intact & secret note stays hidden');

-- 2: It8-C1-1 (Deputy Dee): 'ibo'-upgrade registration-move launder blocked for Deputy Dee too
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_it9_lnd_d', 'registered', 'uc-it9-mv-lndd')$$);
select pg_temp.run_as(4, $$update public.people set sponsor_id = 'ucd' where id = 'uc_it9_lnd_d'$$);
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(4, $$update public.people set biz_class = 'ibo' where id = 'uc_it9_lnd_d'$$) || ':' ||
  (select public.can_undo_pipeline_move('uc-it9-mv-lndd')::text from (select pg_temp.as_login(4)) d) || ':' ||
  pg_temp.run_as(4, $$delete from public.pipeline_moves where id = 'uc-it9-mv-lndd'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'customer', owner_id = 'ucd', sponsor_id = 'ucd' where id = 'uc_it9_lnd_d'$$) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.card_notes where id = 'uc-it9-cn-lndd'$$)),
  'rows=1:false:rows=0:42501:rows=0',
  'It8-D1 (It8-C1-1 Dee): Deputy Dee ibo-upgrade registration-move launder blocked & secret note stays hidden');

-- 3: It8-C1-1 (ATTACK-C1 & ATTACK-A4 'ibo' variants): upgrading target to 'ibo' cannot wipe own-privacy or personal-sale registration moves
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it9_ibo_p', 'registered', 'uc-it9-mv-ibop')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it9_ibo_s', 'registered', 'uc-it9-mv-ibos')$$);
select pg_temp.as_postgres();
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('uc_it9_ibo_p', 'ucw', 'private', 'private', 'totals_only');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv)
values ('uc-it9-s-ibos', 'ucw', 'uc_it9_ibo_s', 'uc_it9_ibo_s', 'Personal PV', date '2026-10-15', 300, 100);
select is(
  pg_temp.run_as(1, $$update public.people set biz_class = 'ibo' where id = 'uc_it9_ibo_p'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it9-mv-ibop'$$) || ':' ||
  pg_temp.q($$select column_id from public.pipeline_cards where person_id = 'uc_it9_ibo_p'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'ibo' where id = 'uc_it9_ibo_s'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it9-mv-ibos'$$) || ':' ||
  pg_temp.q($$select column_id from public.pipeline_cards where person_id = 'uc_it9_ibo_s'$$),
  'rows=1:rows=0:registered:rows=1:rows=0:registered',
  'It8-D1 (It8-C1-1 C1/A4 ibo): upgrading to ibo cannot undo own-privacy or personal-sale registration moves');

-- 4: It8-C1-3 (ATTACK-C4): Register -> attach child customer + customer_cards -> undo refused (DELETE 0)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it9_troj', 'registered', 'uc-it9-mv-troj')$$);
select pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc_it9_mule', 'ucw', 'Trojan Mule', 'customer', 'uc_it9_troj', 'uc_it9_troj')$$);
select pg_temp.run_as(1, $$select public.move_customer_card('uc_it9_mule', 'first_sale', 'uc-it9-cm-mule')$$);
select is(
  (select public.can_undo_pipeline_move('uc-it9-mv-troj')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it9-mv-troj'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'uc_it9_troj'$$),
  'false:rows=0:apprentice',
  'It8-D1 (It8-C1-3): register -> attach child customer + customer_cards -> undo is refused (DELETE 0, target stays apprentice)');

-- 5: It8-C1-6 (ATTACK-C5): crossline mv.owner_id undo refused (DELETE 0, no crossline prospect injection)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_it9_xl', 'registered', 'uc-it9-mv-xl')$$);
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, business_start_date)
values ('uc_it9_xl_b', 'ucw', 'Moved Xline', 'apprentice', 'ucx', (select today - 50 from uct));
update public.pipeline_moves set owner_id = 'uc_it9_xl_b' where id = 'uc-it9-mv-xl';
update public.people set sponsor_id = 'ucl' where id = 'uc_it9_xl';
select is(
  (select public.can_undo_pipeline_move('uc-it9-mv-xl')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-it9-mv-xl'$$) || ':' ||
  pg_temp.q($$select biz_class || ':' || coalesce(owner_id, 'NULL') from public.people where id = 'uc_it9_xl'$$),
  'false:rows=0:apprentice:NULL',
  'It8-D1 (It8-C1-6): crossline mv.owner_id registration undo is refused (DELETE 0, zero crossline prospect injection)');

-- ---------------------------------------------------------------------------
-- 15B. It8-D2: 1-arg move_owners_all_editable() removes hidden-owner oracle
-- ---------------------------------------------------------------------------
-- 6: Single 1-arg overload in pg_proc (no 2-arg overload), catalog locked, returns false on hidden cm & 2-hop pm owners
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select pg_temp.as_postgres();
select is(
  (select count(*)::text || ':' || string_agg(pg_get_function_identity_arguments(p.oid), ',')
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.proname = 'move_owners_all_editable') || ':' ||
  (select public.move_owners_all_editable('uc_it8_cm_race')::text from (select pg_temp.as_login(1)) l1) || ':' ||
  (select public.move_owners_all_editable('uc_it8_lreg')::text from (select pg_temp.as_login(1)) l2),
  '1:p_person_id text:false:false',
  'It8-D2 (It8-R2-1/C1-5/C2-1): move_owners_all_editable has sole 1-arg signature and fails closed on hidden cm & 2-hop pm owners');

-- 7: UPDATE public.people SET sponsor_id = 'uca' (exact hidden cm owner) AND SET sponsor_id = 'ucb' on uc_it8_cm_race BOTH raise 42501
select is(
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'uca' where id = 'uc_it8_cm_race'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucb' where id = 'uc_it8_cm_race'$$),
  '42501:42501',
  'It8-D2: UPDATE sponsor_id on uc_it8_cm_race raises uniform 42501 for both exact hidden cm owner uca and other sponsor ucb');

-- ---------------------------------------------------------------------------
-- 15C. It8-D3: can_assign_contact_owner() need_sales & full board artifacts
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_it9_frg_l', 'ucw', 'Forge T1 Lena',  'apprentice', 'ucl', null,  (select today - 10 from uct)),
  ('uc_it9_frg_d', 'ucw', 'Forge T1 Dee',   'apprentice', 'ucd', null,  (select today - 10 from uct)),
  ('uc_it9_sx_c',  'ucw', 'Sale Xfer Cust', 'customer',   'ucl', 'ucl', null),
  ('uc_it9_ns_c',  'ucw', 'NoSale Contact', 'contact',    'ucl', 'ucl', null),
  ('uc_it9_drp',   'ucw', 'Dropped PC C',   'contact',    'ucl', 'ucl', null),
  ('uc_it9_rtk',   'ucw', 'Rec Task C',     'contact',    'ucl', 'ucl', null),
  ('uc_it9_rnt',   'ucw', 'Rec Note C',     'contact',    'ucl', 'ucl', null),
  ('uc_it9_rmv',   'ucw', 'Rec Move C',     'contact',    'ucl', 'ucl', null),
  ('uc_it9_rsc',   'ucw', 'Rec Cancel C',   'contact',    'ucl', 'ucl', null),
  ('uc_it9_ctk',   'ucw', 'Cust Task P',    'prospect',   'ucl', 'ucl', null),
  ('uc_it9_cnt',   'ucw', 'Cust Note P',    'prospect',   'ucl', 'ucl', null),
  ('uc_it9_cmv',   'ucw', 'Cust Move P',    'prospect',   'ucl', 'ucl', null),
  ('uc_it9_csc',   'ucw', 'Cust Cancel P',  'prospect',   'ucl', 'ucl', null);

insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-it9-s-frgl', 'ucw', 'uc_it9_frg_l', 'uc_it9_frg_l', 'Trojan PV L', date '2026-01-10', 1500, 500),
  ('uc-it9-s-frgd', 'ucw', 'uc_it9_frg_d', 'uc_it9_frg_d', 'Trojan PV D', date '2026-01-11',  900, 300),
  ('uc-it9-s-sxc',  'ucw', 'uc_it9_sx_c',  'ucl',          'Cust Sale',   date '2026-01-12',  300, 100);

insert into public.pipeline_cards (person_id, workspace_id, column_id, dropped_at) values
  ('uc_it9_drp', 'ucw', 'first_meeting', now());
insert into public.card_tasks (id, workspace_id, person_id, entry_id, title, assignee_id, created_by) values
  ('uc-it9-tk-r', 'ucw', 'uc_it9_rtk', null,        'Rec Task',  'ucl', 'ucl'),
  ('uc-it9-tk-c', 'ucw', null,         'uc_it9_ctk','Cust Task', 'ucl', 'ucl');
insert into public.card_notes (id, workspace_id, person_id, entry_id, author_id, body) values
  ('uc-it9-nt-r', 'ucw', 'uc_it9_rnt', null,        'ucl', 'Rec Note'),
  ('uc-it9-nt-c', 'ucw', null,         'uc_it9_cnt','ucl', 'Cust Note');
insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, to_column, milestone, moved_at, moved_by) values
  ('uc-it9-pm-inj', 'ucw', 'uc_it9_rmv', 'ucl', 'contact', 'contact', now() - interval '2 hours', 'ucl');
insert into public.customer_moves (id, workspace_id, entry_id, owner_id, to_column, band, moved_at, moved_by) values
  ('uc-it9-cm-inj', 'ucw', 'uc_it9_cmv', 'ucl', 'contact', 'contact', now() - interval '2 hours', 'ucl');
insert into public.pipeline_step_cancellations (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by) values
  ('uc-it9-sc-r', 'ucw', 'recruiting', 'uc_it9_rsc', 'ucl', 'first_meeting', 'no_show', 'ucl'),
  ('uc-it9-sc-c', 'ucw', 'customer',   'uc_it9_csc', 'ucl', 'first_meeting', 'no_show', 'ucl');

-- 8: It8-C1-2 (ATTACK-A6): demoting own apprentice carrying personal sales onto totals_only Alex fails 42501 for Lena & Dee; Alex totals_only PV stays 300.00
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_frg_l'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'customer', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_frg_d'$$) || ':' ||
  (select total_pv::numeric(10,2)::text
     from (select pg_temp.as_login(1)) l,
          public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2026-01'),
  '42501:42501:300.00',
  'It8-D3 (It8-C1-2 ATTACK-A6): demoting own apprentice with personal sales onto totals_only Alex fails 42501 for Lena & Dee; PV stays 300.00');

-- 9: Transferring Contact carrying sales onto totals_only Alex returns false & raises 42501, while saleless Contact transfer still succeeds
select pg_temp.as_login(1);
select is(
  public.can_assign_contact_owner('uc_it9_sx_c', 'customer', 'uca')::text || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_sx_c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_ns_c'$$),
  'false:42501:rows=1',
  'It8-D3 (It8-C1-2): Contact carrying sales blocked (42501) from transfer onto totals_only Alex while saleless Contact succeeds');

-- 10: It8-R2-2/C2-3a (Reverse): dropped pipeline_cards, recruiting card_tasks/card_notes/pipeline_moves/cancellations all fail 42501 onto recruiting=private
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_drp'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_rtk'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_rnt'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_rmv'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_rsc'$$),
  '42501:42501:42501:42501:42501',
  'It8-D3 (It8-R2-2/C2-3a): dropped pipeline_cards & recruiting tasks/notes/moves/cancellations all fail 42501 onto recruiting=private');

-- 11: It8-R2-2 (Forward): customer card_tasks/card_notes/customer_moves/cancellations on prospect all fail 42501 onto contacts=private
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_ctk'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_cnt'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_cmv'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_it9_csc'$$),
  '42501:42501:42501:42501',
  'It8-D3 (It8-R2-2): customer tasks/notes/moves/cancellations on prospect all fail 42501 onto contacts=private');

-- ---------------------------------------------------------------------------
-- 15D. It8-D4: people_guard() Tier-1 demote-to-self sales guard
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, business_start_date) values
  ('uc_it9_dm_s',  'ucw', 'Demote Self Sale', 'apprentice', 'ucd', (select today - 8 from uct)),
  ('uc_it9_dm_ok', 'ucw', 'Demote Self Open', 'apprentice', 'ucd', (select today - 8 from uct));
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv)
values ('uc-it9-s-dms', 'ucw', 'uc_it9_dm_s', 'uca', 'Restricted Seller Sale', date '2026-10-16', 240, 80);

-- 12: It8-C2-3b: Tier-1 demote-to-self with restricted seller's hidden sale raises 42501; open Tier-1 demote-to-self succeeds
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  (select public.can_delete_team_member('uc_it9_dm_s')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it9_dm_s'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_it9_dm_ok'$$),
  'false:42501:rows=1',
  'It8-D4 (It8-C2-3b): Tier-1 demote-to-self with restricted seller sale raises 42501 while open Tier-1 demote-to-self succeeds');

-- ---------------------------------------------------------------------------
-- 15E. It8-D5: Symmetric zero-oracle archived_at UPDATE & pre-archived INSERT
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it9_d_cust', 'ucw', 'Dual Cust Arch', 'customer', 'uca', 'uca'),
  ('uc_it9_d_cont', 'ucw', 'Dual Cont Arch', 'contact',  'uca', 'uca');
insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_it9_d_cust', 'ucw', 'first_meeting'),
  ('uc_it9_d_cont', 'ucw', 'first_meeting');
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id, created_by) values
  ('uc-it9-tk-dc1', 'ucw', 'uc_it9_d_cust', 'Dual Cust Rec Task', 'uca', 'uca'),
  ('uc-it9-tk-dc2', 'ucw', 'uc_it9_d_cont', 'Dual Cont Rec Task', 'uca', 'uca');

-- 13: It8-C1-4/R2-3: under contacts=edit, recruiting=private, archiving dual customer & dual contact raises 42501 for Lena & Dee; Alex tasks stay 2
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set archived_at = now() where id = 'uc_it9_d_cust'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set archived_at = now() where id = 'uc_it9_d_cont'$$) || ':' ||
  (select count(*)::text
     from (select pg_temp.as_login(2)) a,
          public.card_tasks ct
     join public.people p on p.id = ct.person_id
    where ct.id in ('uc-it9-tk-dc1', 'uc-it9-tk-dc2') and p.archived_at is null),
  '42501:42501:2',
  'It8-D5 (It8-C1-4/R2-3): reverse-asymmetry archive of dual customer/contact raises 42501 for Lena & Dee; Alex recruiting tasks stay intact');

-- 14: It8-C1-4: pre-archived INSERT blocked 42501 under contacts=private|view, recruiting=private, and 2-hop restricted ancestor; open & self succeed; visible non-Tier-1 stays 23514
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at)
    values ('uc_it9_pa1', 'ucw', 'PreArch Fwd', 'prospect', 'uca', 'uca', now())$$) || ':' ||
  pg_temp.try_as(4, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at)
    values ('uc_it9_pa2', 'ucw', 'PreArch Dee', 'prospect', 'uca', 'uca', now())$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at)
    values ('uc_it9_pa3', 'ucw', 'PreArch 2H',  'prospect', 'ucb', 'ucb', now())$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at)
    values ('uc_it9_pa4', 'ucw', 'PreArch Rev', 'contact', 'uca', 'uca', now())$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at)
    values ('uc_it9_pa5', 'ucw', 'PreArch NonT1', 'contact', 'uc_it9_d_cont', 'uc_it9_d_cont', now())$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at)
    values ('uc_it9_pa6', 'ucw', 'PreArch Open', 'contact', 'uca', 'uca', now())$$),
  '42501:42501:42501:rows=1:42501:23514:rows=1:rows=1',
  'It8-D5 (It8-C1-4): pre-archived INSERT raises 42501 under asymmetric/2-hop privacy, preserves 23514 for visible non-Tier-1, and succeeds when open');

-- ---------------------------------------------------------------------------
-- 15F. It8-D6: Demoted-Contact own upline_privacy in person_counts RPCs
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_it9_dem_k', 'ucw', 'Demoted Kid', 'prospect', 'uc_3h_dem', 'uc_3h_dem');
insert into public.customer_moves (id, workspace_id, entry_id, owner_id, to_column, band, moved_at, moved_by) values
  ('uc-it9-dem-cm', 'ucw', 'uc_it9_dem_k', 'uc_3h_dem', 'on_ditto', 'on_ditto', now(), 'uca');
insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, to_column, milestone, moved_at, moved_by) values
  ('uc-it9-dem-pm', 'ucw', 'uc_it9_dem_k', 'uc_3h_dem', 'first_plan', 'first_plan', now(), 'uca');

-- 15: It8-P1-1: demoted Contact owner uc_3h_dem with own private/private under open uca returns 0 rows on BOTH counts RPCs; asymmetric & open parity preserved
update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uc_3h_dem';
select is(
  (select pg_temp.run_as(1, $$select 1 from public.customer_person_counts(array['uc_3h_dem'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.pipeline_person_counts(array['uc_3h_dem'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.customer_person_counts(array['uc_3h_dem'], (select today from uct), (select today from uct))$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.pipeline_person_counts(array['uc_3h_dem'], (select today from uct), (select today from uct))$$)) || '|' ||
  (select case when pg_temp.q($$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uc_3h_dem' returning 'ok'$$) = 'ok'
               then (select pg_temp.run_as(1, $$select 1 from public.customer_person_counts(array['uc_3h_dem'], (select today from uct), (select today from uct))$$)) || ':' ||
                    (select pg_temp.run_as(1, $$select 1 from public.pipeline_person_counts(array['uc_3h_dem'], (select today from uct), (select today from uct))$$))
               else 'ERR' end),
  'rows=0:rows=0:rows=0:rows=0|rows=1:rows=1',
  'It8-D6 (It8-P1-1): demoted Contact owner uc_3h_dem with own private/private returns 0 rows from customer_person_counts & pipeline_person_counts (1:1 when open)');

-- ---------------------------------------------------------------------------
-- 15G. It8-D7: public.pv_overrides view-only write guard
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.pv_overrides (workspace_id, person_id, month, pv, set_by) values
  ('ucw', 'uc_it8_vw_c', '2026-10', 50, 'uca'),
  ('ucw', 'uc_it8_vw_p', '2026-10', 75, 'uca');

-- 16: It8-C2-2: under view/view, Lena & Dee blocked from INSERT (42501), UPDATE (0), DELETE (0) on pv_overrides for view-only Contact & Prospect; SELECT & Tier-1 writes stay allowed
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$insert into public.pv_overrides (workspace_id, person_id, month, pv) values ('ucw', 'uc_it8_vw_c', '2026-11', 999)$$) || ':' ||
  pg_temp.try_as(4, $$insert into public.pv_overrides (workspace_id, person_id, month, pv) values ('ucw', 'uc_it8_vw_p', '2026-11', 999)$$) || ':' ||
  pg_temp.run_as(1, $$update public.pv_overrides set pv = 888 where person_id = 'uc_it8_vw_c' and month = '2026-10'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pv_overrides where person_id = 'uc_it8_vw_p' and month = '2026-10'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.pv_overrides where person_id = 'uc_it8_vw_c' and month = '2026-10'$$)) || ':' ||
  pg_temp.try_as(1, $$insert into public.pv_overrides (workspace_id, person_id, month, pv) values ('ucw', 'uca', '2026-11', 250)$$),
  '42501:42501:rows=0:rows=0:rows=1:rows=1',
  'It8-D7 (It8-C2-2): pv_overrides blocks INSERT/UPDATE/DELETE for view-only Contacts & Prospects while preserving SELECT & Tier-1 upline overrides');

-- ---------------------------------------------------------------------------
-- 15H. It8-D8: public.activity "log activity" blocks stepcancel-% & cancellationId
-- ---------------------------------------------------------------------------
-- 17: It8-C2-4: client INSERT with id like 'stepcancel-%' (existing or fake -> zero 23505 oracle) or meta ? 'cancellationId' raises 42501
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary, meta)
    values ('uc-it9-spoof-cid', 'ucw', 'Lena', 'ucl', 'person', 'uc_it8_act_d', 'uc_it8_act_d', 'note', 'Spoofed', '{"cancellationId":"uc-it8-scr"}'::jsonb)$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary, meta)
    values ('stepcancel-uc-it8-scr', 'ucw', 'Lena', 'ucl', 'person', 'uc_it8_act_d', 'uc_it8_act_d', 'note', 'Probe Existing', '{}'::jsonb)$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary, meta)
    values ('stepcancel-uc-it9-fake', 'ucw', 'Lena', 'ucl', 'person', 'uc_it8_act_d', 'uc_it8_act_d', 'note', 'Preoccupy Fake', '{}'::jsonb)$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary, meta)
    values ('uc-it9-plain-ok', 'ucw', 'Lena', 'ucl', 'person', 'uc_it8_act_d', 'uc_it8_act_d', 'note', 'Legit Note', '{}'::jsonb)$$),
  '42501:42501:42501:rows=1',
  'It8-D8 (It8-C2-4): public.activity blocks client stepcancel-% (zero 23505 oracle) & cancellationId inserts while permitting plain notes');

-- ---------------------------------------------------------------------------
-- 15I. It8-D9: shared_cost_members, cost_overrides, & payments hardening
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.shared_costs (id, workspace_id, event_id, name, total, owner_id) values
  ('uc-it9-scl', 'ucw', 'uc_ev1', 'Lena Shared Room', 200, 'ucl'),
  ('uc-it9-sca', 'ucw', 'uc_ev1', 'Alex Shared Room', 200, 'uca');
insert into public.shared_cost_members (cost_id, person_id) values
  ('uc-it9-scl', 'uc_it8_vw_c'),
  ('uc-it9-sca', 'uc_it8_vw_c'),
  ('uc-it9-sca', 'ucx');
insert into public.cost_overrides (cost_id, person_id, amount) values
  ('uc-it9-scl', 'uc_it8_vw_c', 40),
  ('uc-it9-sca', 'uc_it8_vw_c', 40),
  ('uc-it9-sca', 'ucx',         60);
insert into public.payments (cost_id, person_id, ref, amount) values
  ('uc-it9-sca', 'uc_it8_vw_c', 'ref-it9-priv', 40),
  ('uc-it9-sca', 'ucx',         'ref-it9-xlin', 60);

-- 18: It8-C2-5 (View-only writes): organizer Lena blocked from opt-in (42501), opt-out (0), & cost_overrides INSERT/UPDATE/DELETE on view-only Contact;
--     Tier-1 downline/crossline overrides & candidate self opt-in/out stay allowed
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'view' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$insert into public.shared_cost_members (cost_id, person_id) values ('uc-it9-scl', 'uc_it8_vw_p')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.shared_cost_members where cost_id = 'uc-it9-scl' and person_id = 'uc_it8_vw_c'$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.cost_overrides (cost_id, person_id, amount) values ('uc-it9-scl', 'uc_it8_vw_p', 50)$$) || ':' ||
  pg_temp.run_as(1, $$update public.cost_overrides set amount = 99 where cost_id = 'uc-it9-scl' and person_id = 'uc_it8_vw_c'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.cost_overrides where cost_id = 'uc-it9-scl' and person_id = 'uc_it8_vw_c'$$) || '|' ||
  pg_temp.try_as(1, $$insert into public.shared_cost_members (cost_id, person_id) values ('uc-it9-scl', 'uca')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.cost_overrides (cost_id, person_id, amount) values ('uc-it9-scl', 'ucx', 75)$$) || ':' ||
  pg_temp.run_as(6, $$insert into public.shared_cost_members (cost_id, person_id) values ('uc-it9-scl', 'ucc')$$) || ':' ||
  pg_temp.run_as(6, $$delete from public.shared_cost_members where cost_id = 'uc-it9-scl' and person_id = 'ucc'$$),
  '42501:rows=0:42501:rows=0:rows=0|rows=1:rows=1:rows=1:rows=1',
  'It8-D9 (It8-C2-5): shared_cost_members & cost_overrides block view-only Contact writes while preserving Tier-1 room-split & candidate self opt-in/out');

-- 19: It8-C2-5 (Private reads & workspace isolation): private Contact hidden across shared_cost_members/cost_overrides/payments for Lena/Dee/Xavier;
--     owner Alex sees own Contact, crossline Tier-1 room-split stays visible, cross-workspace override raises 42501
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uca'$$);
select is(
  (select pg_temp.run_as(1, $$select 1 from public.shared_cost_members where cost_id = 'uc-it9-sca' and person_id = 'uc_it8_vw_c'$$)) || ':' ||
  (select pg_temp.run_as(5, $$select 1 from public.shared_cost_members where cost_id = 'uc-it9-sca' and person_id = 'uc_it8_vw_c'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.cost_overrides where cost_id = 'uc-it9-sca' and person_id = 'uc_it8_vw_c'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.payments where cost_id = 'uc-it9-sca' and person_id = 'uc_it8_vw_c'$$)) || '|' ||
  (select pg_temp.run_as(2, $$select 1 from public.shared_cost_members where cost_id = 'uc-it9-sca' and person_id = 'uc_it8_vw_c'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.shared_cost_members where cost_id = 'uc-it9-sca' and person_id = 'ucx'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.cost_overrides where cost_id = 'uc-it9-sca' and person_id = 'ucx'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.payments where cost_id = 'uc-it9-sca' and person_id = 'ucx'$$)) || ':' ||
  pg_temp.try_as(1, $$insert into public.cost_overrides (cost_id, person_id, amount) values ('uc-it9-scl', 'ucz1', 10)$$),
  'rows=0:rows=0:rows=0:rows=0|rows=1:rows=1:rows=1:rows=1:42501',
  'It8-D9 (It8-C2-5): shared_cost_members/cost_overrides/payments hide private Contacts, preserve Tier-1 crossline room-splits, and block cross-workspace overrides');

-- ===========================================================================
-- SECTION 16: Iteration 10 Hardening Regressions (It9-D1..It9-D10)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 16A. It9-D1: can_undo_pipeline_move() Tier-1 non-registered launder & fallback-to-sponsor protection
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i10_f1a',  'ucw', 'F1 NonReg App',   'customer',   'uca', 'uca', null),
  ('uc_i10_f1d',  'ucw', 'F1 NonReg Dee',   'customer',   'uca', 'uca', null),
  ('uc_i10_f1i',  'ucw', 'F1 NonReg Ibo',   'customer',   'uca', 'uca', null),
  ('uc_i10_post', 'ucw', 'PostReg Step T1', 'apprentice', 'uca', null,  (select today - 5 from uct)),
  ('uc_i10_bob',  'ucw', 'Demoted Owner',   'apprentice', 'uca', null,  (select today - 30 from uct)),
  ('uc_i10_p1',   'ucw', 'Fallback Dem P1', 'customer',   'uc_i10_bob', 'uc_i10_bob', null),
  ('uc_i10_delo', 'ucw', 'Deleted Owner',   'apprentice', 'uca', null,  (select today - 30 from uct)),
  ('uc_i10_p2',   'ucw', 'Fallback Del P2', 'customer',   'uc_i10_delo', 'uc_i10_delo', null),
  ('uc_i10_p5c',  'ucw', 'SelfOwner P5C',   'customer',   'ucl', 'ucl', null),
  ('uc_i10_xown', 'ucw', 'CrossOwn Reg',    'customer',   'ucb', 'ucb', null);

insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_i10_f1a', 'ucw', 'not_contacted'),
  ('uc_i10_f1d', 'ucw', 'not_contacted'),
  ('uc_i10_f1i', 'ucw', 'not_contacted'),
  ('uc_i10_p1',  'ucw', 'not_contacted'),
  ('uc_i10_p2',  'ucw', 'not_contacted'),
  ('uc_i10_p5c', 'ucw', 'not_contacted'),
  ('uc_i10_xown','ucw', 'not_contacted');

insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-i10-cn-f1a', 'ucw', 'uc_i10_f1a', 'uca', 'SECRET F1 APP NOTE'),
  ('uc-i10-cn-f1d', 'ucw', 'uc_i10_f1d', 'uca', 'SECRET F1 DEE NOTE'),
  ('uc-i10-cn-f1i', 'ucw', 'uc_i10_f1i', 'uca', 'SECRET F1 IBO NOTE'),
  ('uc-i10-cn-p1',  'ucw', 'uc_i10_p1',  'uca', 'SECRET FALLBACK DEM NOTE'),
  ('uc-i10-cn-p2',  'ucw', 'uc_i10_p2',  'uca', 'SECRET FALLBACK DEL NOTE'),
  ('uc-i10-cn-p5c', 'ucw', 'uc_i10_p5c', 'uca', 'SECRET SELFOWN LOCK NOTE'),
  ('uc-i10-cn-xow', 'ucw', 'uc_i10_xown','ucb', 'SECRET XOWNER NOTE');

-- T1 (Alex & Bea open): Lena/Dee move to non-reg column, direct-promote & re-sponsor
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i10_f1a', 'first_plan', 'uc-i10-mv-f1a')$$);
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_i10_f1d', 'first_plan', 'uc-i10-mv-f1d')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i10_f1i', 'first_plan', 'uc-i10-mv-f1i')$$);
select pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'ucl' where id = 'uc_i10_f1a'$$);
select pg_temp.run_as(4, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'ucl' where id = 'uc_i10_f1d'$$);
select pg_temp.run_as(1, $$update public.people set biz_class = 'ibo',        owner_id = null, sponsor_id = 'ucl' where id = 'uc_i10_f1i'$$);

-- 1: It9-D1 (It9-C1-1): pre-registration move undo on Tier-1 (apprentice & ibo) blocked for Lena & Dee; hidden notes stay 0 & demote/hard-delete blocked
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  (select public.can_undo_pipeline_move('uc-i10-mv-f1a')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-f1a'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i10_f1a'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-i10-cn-f1a'$$)) || '|' ||
  pg_temp.run_as(4, $$delete from public.pipeline_moves where id = 'uc-i10-mv-f1d'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i10_f1d'$$) || '|' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-f1i'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i10_f1i'$$),
  'false:rows=0:42501:rows=0|rows=0:42501|rows=0:rows=0',
  'It9-D1 (It9-C1-1): pre-registration pipeline_moves undo on Tier-1 apprentice & ibo blocked for Lena & Dee; provenance & notes stay protected');

-- 2: It9-D1 (It9-C1-1 6D): post-registration custom step move undo blocked under target own upline_privacy OR when re-sponsored away from restricted mv.owner_id; open undo succeeds
select pg_temp.as_postgres();
insert into public.pipeline_steps (id, workspace_id, owner_id, band, label, position)
values ('uc-i10-ps1', 'ucw', 'ucl', 'registered', 'Kickoff', 1);
insert into public.pipeline_cards (person_id, workspace_id, column_id)
values ('uc_i10_post', 'ucw', 'registered');
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i10_post', 'uc-i10-ps1', 'uc-i10-mv-post')$$);
select pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_i10_post'$$);
select is(
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-post'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  (select case when pg_temp.q($$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values ('uc_i10_post', 'ucw', 'private', 'edit', 'detailed') returning person_id$$) = 'uc_i10_post'
               then pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-post'$$)
               else 'ERR' end) || ':' ||
  (select case when pg_temp.q($$delete from public.upline_privacy where person_id = 'uc_i10_post' returning person_id$$) = 'uc_i10_post'
               then pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-post'$$)
               else 'ERR' end),
  'rows=1:rows=0:rows=1:rows=0:rows=1',
  'It9-D1 (6D): post-registration custom step undo blocked on re-sponsored restricted mv.owner_id or target own upline_privacy; open undo succeeds');

-- 3: It9-D1 (It9-P1-1 / It9-R2-1 P1): demoted mv.owner_id fallback-to-sponsor registration undo blocked; hidden customer notes stay 0
select pg_temp.as_postgres();
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i10_p1', 'registered', 'uc-i10-mv-p1')$$);
select pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_i10_p1'$$);
select pg_temp.run_as(1, $$update public.people set biz_class = 'contact', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i10_bob'$$);
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  (select public.can_undo_pipeline_move('uc-i10-mv-p1')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-p1'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-i10-cn-p1'$$)),
  'false:rows=0:rows=0',
  'It9-D1 (It9-P1-1 / It9-R2-1 P1): demoted mv.owner_id fallback-to-sponsor registration undo blocked; hidden customer notes stay 0');

-- 4: It9-D1 (It9-R2-1 P2, P5_1C & cross-owner): deleted (NULL) mv.owner_id, self mv.owner_id, & open mv.owner_id with restricted other customer_moves ALL blocked
select pg_temp.as_postgres();
update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id in ('uca', 'ucb');
insert into public.customer_moves (id, workspace_id, entry_id, owner_id, to_column, band, moved_at, moved_by) values
  ('uc-i10-cm-p2',  'ucw', 'uc_i10_p2',  'uca', 'first_sale', 'first_sale', now() - interval '2 hours', 'uca'),
  ('uc-i10-cm-p5c', 'ucw', 'uc_i10_p5c', 'uca', 'first_sale', 'first_sale', now() - interval '2 hours', 'uca'),
  ('uc-i10-cm-xow', 'ucw', 'uc_i10_xown','ucb', 'first_sale', 'first_sale', now() - interval '2 hours', 'ucb');
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i10_p2',  'registered', 'uc-i10-mv-p2')$$);
select pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl' where id = 'uc_i10_p2'$$);
select pg_temp.run_as(1, $$delete from public.people where id = 'uc_i10_delo'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i10_p5c', 'registered', 'uc-i10-mv-p5c')$$);
select pg_temp.run_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i10_xown'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i10_xown','registered', 'uc-i10-mv-xow')$$);
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select pg_temp.run_as(3, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'ucb'$$);
select is(
  (select public.can_undo_pipeline_move('uc-i10-mv-p2')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-p2'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-i10-cn-p2'$$)) || '|' ||
  (select public.can_undo_pipeline_move('uc-i10-mv-p5c')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-p5c'$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  (select public.can_undo_pipeline_move('uc-i10-mv-xow')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i10-mv-xow'$$),
  'false:rows=0:rows=0|false:rows=0|rows=1:false:rows=0',
  'It9-D1 (It9-R2-1 P2/P5_1C/cross-owner): deleted/NULL, self, & cross-owner restricted-provenance registration undos all fail closed');

-- ---------------------------------------------------------------------------
-- 16B. It9-D2: Zero-move provenance seeds in 1-arg move_owners_all_editable()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, added_by, business_start_date) values
  ('uc_i10_zm_sc', 'ucw', 'ZeroMove Cancel', 'customer',   'uca', 'uca', null,  null),
  ('uc_i10_zm_nt', 'ucw', 'ZeroMove NoteTk', 'customer',   'uca', 'uca', null,  null),
  ('uc_i10_zm_ab', 'ucw', 'ZeroMove AddBy',  'customer',   'uca', 'uca', 'uca', null),
  ('uc_i10_up_ok', 'ucw', 'Upline Note T1',  'apprentice', 'uca', null,  'ucl', (select today - 10 from uct));

insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_i10_zm_sc', 'ucw', 'not_contacted'),
  ('uc_i10_zm_nt', 'ucw', 'not_contacted'),
  ('uc_i10_zm_ab', 'ucw', 'not_contacted');
insert into public.pipeline_step_cancellations (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by) values
  ('uc-i10-sc-zm', 'ucw', 'customer', 'uc_i10_zm_sc', 'uca', 'first_meeting', 'no_show', 'uca');
insert into public.card_notes (id, workspace_id, person_id, entry_id, author_id, body) values
  ('uc-i10-cn-zmsc', 'ucw', null,            'uc_i10_zm_sc', 'uca', 'ZERO-MOVE CANCEL SECRET'),
  ('uc-i10-cn-zmnt', 'ucw', null,            'uc_i10_zm_nt', 'uca', 'ZERO-MOVE NOTE SECRET'),
  ('uc-i10-cn-upok', 'ucw', 'uc_i10_up_ok',  null,           'ucl', 'Upline coaching note');
insert into public.card_tasks (id, workspace_id, person_id, entry_id, title, assignee_id, created_by) values
  ('uc-i10-tk-zmnt', 'ucw', null,            'uc_i10_zm_nt', 'ZERO-MOVE TASK SECRET', 'uca', 'uca'),
  ('uc-i10-tk-upok', 'ucw', 'uc_i10_up_ok',  null,           'Upline task',           'ucl', 'ucl');

-- T1 (Alex open): Lena direct-promotes & re-sponsors all 3 zero-move Contacts
select pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, sponsor_id = 'ucl' where id in ('uc_i10_zm_sc', 'uc_i10_zm_nt', 'uc_i10_zm_ab')$$);

-- 5: It9-D2 (It9-P1-2 PROBE 3): zero-move cancellation + note blocks move_owners_all_editable, can_delete_team_member, demote & hard-delete
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  (select public.move_owners_all_editable('uc_i10_zm_sc')::text || ':' || public.can_delete_team_member('uc_i10_zm_sc')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i10_zm_sc'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i10_zm_sc'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.pipeline_step_cancellations where id = 'uc-i10-sc-zm'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-i10-cn-zmsc'$$)),
  'false:false:42501:rows=0:rows=0:rows=0',
  'It9-D2 (It9-P1-2 PROBE 3): zero-move pipeline_step_cancellations + card_notes block demote & hard-delete under privacy');

-- 6: It9-D2 (It9-P1-2 PROBE 3B + added_by): zero-move pure card_notes+card_tasks AND bare added_by both block demote & hard-delete
select is(
  (select public.can_delete_team_member('uc_i10_zm_nt')::text || ':' || public.can_delete_team_member('uc_i10_zm_ab')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i10_zm_nt'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i10_zm_ab'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-i10-cn-zmnt'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_tasks where id = 'uc-i10-tk-zmnt'$$)),
  'false:false:42501:42501:rows=0:rows=0',
  'It9-D2 (It9-P1-2 PROBE 3B): zero-move/zero-cancel card_notes+card_tasks and bare added_by block demote & hide artifacts');

-- 7: It9-D2 upline non-regression: upline Lena's note, task, & added_by on Alex's open downline NEVER falsely block Alex
select pg_temp.as_login(2);
select is(
  public.move_owners_all_editable('uc_i10_up_ok')::text || ':' ||
  public.can_delete_team_member('uc_i10_up_ok')::text,
  'true:true',
  'It9-D2: upline-authored note/task/added_by on Alex open downline does not falsely block Alex');

-- ---------------------------------------------------------------------------
-- 16C. It9-D3: Seller hard-delete sales.person_id ON DELETE SET NULL PV forgery guard
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i10_sel_t1', 'ucw', 'Seller T1',   'apprentice', 'ucl', null,  (select today - 20 from uct)),
  ('uc_i10_sel_c',  'ucw', 'Seller Cont', 'contact',    'ucl', 'ucl', null),
  ('uc_i10_buy_1',  'ucw', 'Buyer 1',     'customer',   'uca', 'uca', null),
  ('uc_i10_buy_2',  'ucw', 'Buyer 2',     'customer',   'uca', 'uca', null);
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i10-s-base', 'ucw', 'uc_k1',        'uca',           'Base Nov',  date '2025-11-01',  900, 300),
  ('uc-i10-s-t1',   'ucw', 'uc_i10_buy_1', 'uc_i10_sel_t1', 'Trojan T1', date '2025-11-02', 1500, 500),
  ('uc-i10-s-c',    'ucw', 'uc_i10_buy_2', 'uc_i10_sel_c',  'Trojan C',  date '2025-11-03', 1200, 400);

-- 8: It9-D3 (It9-C1-2): hard-deleting Tier-1 seller OR Contact seller whose buyer is under totals_only Alex fails for Lena & Dee; PV stays 300.00
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  (select public.can_delete_team_member('uc_i10_sel_t1')::text || ':' || public.can_delete_contact('ucl', 'uc_i10_sel_c')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i10_sel_t1'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_i10_sel_t1'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i10_sel_c'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_i10_sel_c'$$) || ':' ||
  (select total_pv::numeric(10,2)::text
     from (select pg_temp.as_login(1)) l,
          public.downline_monthly_sales_totals()
    where person_id = 'uca' and month = '2025-11'),
  'false:false:rows=0:rows=0:rows=0:rows=0:300.00',
  'It9-D3 (It9-C1-2): hard-deleting Tier-1 or Contact seller blocked when buyer is unwritable under totals_only; Alex PV stays 300.00');

-- ---------------------------------------------------------------------------
-- 16D. It9-D4: Recursive Contact subtree CTE in can_assign_contact_owner() & can_delete_team_member()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i10_st_b1', 'ucw', 'SubT1 Prosp',   'apprentice', 'ucl',         null,          (select today - 20 from uct)),
  ('uc_i10_st_p1', 'ucw', 'SubProsp Kid',  'prospect',   'uc_i10_st_b1','uc_i10_st_b1', null),
  ('uc_i10_st_c1', 'ucw', 'SubParent C',   'contact',    'ucl',         'ucl',         null),
  ('uc_i10_st_p2', 'ucw', 'SubProsp C2',   'prospect',   'uc_i10_st_c1','uc_i10_st_c1', null),
  ('uc_i10_st_b2', 'ucw', 'SubT1 Sale',    'apprentice', 'ucl',         null,          (select today - 20 from uct)),
  ('uc_i10_st_k2', 'ucw', 'SubCust Sale',  'customer',   'uc_i10_st_b2','uc_i10_st_b2', null),
  ('uc_i10_st_b3', 'ucw', 'SubT1 PrivKid', 'apprentice', 'ucl',         null,          (select today - 20 from uct)),
  ('uc_i10_st_dp', 'ucw', 'DemPriv Kid',   'contact',    'uc_i10_st_b3','uc_i10_st_b3', null),
  ('uc_i10_st_b4', 'ucw', 'SubT1 XSale',   'apprentice', 'ucl',         null,          (select today - 20 from uct)),
  ('uc_i10_st_k4', 'ucw', 'SubCust XSale', 'customer',   'uc_i10_st_b4','uc_i10_st_b4', null),
  ('uc_i10_st_b5', 'ucw', 'SubT1 Prov',    'apprentice', 'ucl',         null,          (select today - 20 from uct)),
  ('uc_i10_st_k5', 'ucw', 'SubCust Prov',  'customer',   'uc_i10_st_b5','uc_i10_st_b5', null);

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_i10_st_p1', 'ucw', 'first_meeting'),
  ('uc_i10_st_p2', 'ucw', 'first_meeting');
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id, created_by) values
  ('uc-i10-tk-st1', 'ucw', 'uc_i10_st_p1', 'SubTask 1', 'ucl', 'ucl'),
  ('uc-i10-tk-st2', 'ucw', 'uc_i10_st_p2', 'SubTask 2', 'ucl', 'ucl');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i10-s-st2', 'ucw', 'uc_i10_st_k2', 'ucl', 'SubPack',  date '2026-06-01', 150, 75),
  ('uc-i10-s-st4', 'ucw', 'uc_i10_st_k4', 'uca', 'HidXSale', date '2026-06-02', 200, 80);
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values
  ('uc_i10_st_dp', 'ucw', 'private', 'private', 'totals_only');
insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-i10-cn-st5', 'ucw', 'uc_i10_st_k5', 'uca', 'Subtree hidden provenance note');

-- 9: It9-D4 (It9-C2-1 Repro 1): Contact subtree carrying prospect/cards/tasks/sales blocked from entering restricted Alex; self-owner helper returns false
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i10_st_b1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i10_st_c1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i10_st_b2'$$) || ':' ||
  (select public.can_assign_contact_owner('uc_i10_st_c1', 'contact', 'uc_i10_st_c1')::text from (select pg_temp.as_login(1)) l),
  '42501:42501:42501:false',
  'It9-D4 (It9-C2-1): recursive Contact subtree blocks recruiting & sales injection into restricted owner, and self-owner returns false');

-- 10: It9-D4 (It9-C2-1 N1e/N1f): Tier-1 owning privacy-restricted child Contact, hidden-seller sale child, or restricted-provenance child blocked from delete & demote-to-self
select is(
  (select public.can_delete_team_member('uc_i10_st_b3')::text || ':' ||
          public.can_delete_team_member('uc_i10_st_b4')::text || ':' ||
          public.can_delete_team_member('uc_i10_st_b5')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i10_st_b3'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i10_st_b3'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i10_st_b4'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i10_st_b5'$$),
  'false:false:false:rows=0:42501:42501:42501',
  'It9-D4 (It9-C2-1): can_delete_team_member() blocks delete/demote when Contact descendant has own privacy, unwritable sale, or restricted provenance');

-- ---------------------------------------------------------------------------
-- 16E. It9-D5: Pre-archived transfer, 1-step transfer+archive, & 1-step demote+archive
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, archived_at, archived_by, business_start_date) values
  ('uc_i10_pa_p',  'ucw', 'PreArch Prosp',  'prospect',   'ucl', 'ucl', now(), 'ucl', null),
  ('uc_i10_lv_p',  'ucw', 'Live Prosp',     'prospect',   'ucl', 'ucl', null,  null,  null),
  ('uc_i10_pa_c',  'ucw', 'PreArch Cont',   'contact',    'ucl', 'ucl', now(), 'ucl', null),
  ('uc_i10_lv_c',  'ucw', 'Live Cont',      'contact',    'ucl', 'ucl', null,  null,  null),
  ('uc_i10_dm_t1', 'ucw', 'DemArch T1',     'apprentice', 'ucl', null,  null,  null,  (select today - 15 from uct));

-- 11: It9-D5 (It9-R2-2 P3A..P3E): pre-archived transfer, 1-step transfer+archive, & 1-step demote+archive blocked under asymmetric privacy; open succeeds
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i10_pa_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca', archived_at = now() where id = 'uc_i10_lv_p'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'private', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i10_pa_c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca', archived_at = now() where id = 'uc_i10_lv_c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact', owner_id = 'uca', sponsor_id = 'uca', archived_at = now() where id = 'uc_i10_dm_t1'$$) || ':' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca', archived_at = now() where id = 'uc_i10_lv_c'$$),
  '42501:42501:rows=1:42501:42501:42501:rows=1:rows=1',
  'It9-D5 (It9-R2-2 P3A..P3E): pre-archived transfer, 1-step transfer+archive, & 1-step demote+archive raise 42501 under asymmetric privacy and succeed when open');

-- ---------------------------------------------------------------------------
-- 16F. It9-D6: Symmetric forward-asymmetry customer-track guard in people_guard()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, ditto_since, monthly_volume) values
  ('uc_i10_fc_p', 'ucw', 'Fwd Inject P', 'prospect', 'uca', 'uca', null,              0),
  ('uc_i10_fc_d', 'ucw', 'Fwd Dual C',   'customer', 'uca', 'uca', date '2026-01-10', 200);
insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_i10_fc_p', 'ucw', 'contact'),
  ('uc_i10_fc_d', 'ucw', 'contact');

-- 12: It9-D6 (It9-C1-3): under contacts=private & contacts=view (with recruiting=edit), Lena & Dee blocked from customer/contact biz_class, ditto_since, & monthly_volume writes while notes stay editable
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', ditto_since = date '2026-02-01', monthly_volume = 777 where id = 'uc_i10_fc_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact' where id = 'uc_i10_fc_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect', ditto_since = null, monthly_volume = 0 where id = 'uc_i10_fc_d'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set monthly_volume = 999 where id = 'uc_i10_fc_d'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set ditto_since = date '2026-03-01' where id = 'uc_i10_fc_d'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set notes = 'Rec note ok' where id = 'uc_i10_fc_d'$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'prospect' where id = 'uc_i10_fc_d'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_i10_fc_p'$$),
  '42501:42501:42501:42501:42501:rows=1|rows=1:42501:42501',
  'It9-D6 (It9-C1-3): forward-asymmetry blocks customer/contact biz_class, ditto_since, & monthly_volume mutations under private & view while keeping shared notes editable');

-- ---------------------------------------------------------------------------
-- 16G. It9-D7: Leader-who-is-deputy self-demote block
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, business_start_date) values
  ('uc_i10_grd', 'ucw', 'Grand Leader', 'ibo', null, (select today - 1200 from uct));
insert into public.members (workspace_id, person_id, role) values
  ('ucw', 'uc_i10_grd', 'leader');
update public.people set sponsor_id = 'uc_i10_grd' where id in ('ucl', 'ucx');
insert into public.deputies (workspace_id, leader_id, deputy_id, added_by) values
  ('ucw', 'uc_i10_grd', 'ucl', 'uc_i10_grd');
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('ucx', 'ucw', 'private', 'private', 'totals_only')
on conflict (person_id) do update set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only';
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i10-s-xbase', 'ucw', 'ucx', 'ucx', 'X Base', date '2026-03-01', 300, 100),
  ('uc-i10-s-lself', 'ucw', 'ucl', 'ucl', 'L Self', date '2026-03-02', 1500, 500);

-- 13: It9-D7 (It9-C1-4): leader-who-is-deputy Lena cannot self-demote onto crossline Xavier (42501) or self; restore ucl/ucx roots cleanly after
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer', owner_id = 'ucx', sponsor_id = 'ucx' where id = 'ucl'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact',  owner_id = 'uc_i10_grd', sponsor_id = 'uc_i10_grd' where id = 'ucl'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'ucl'$$),
  '42501:42501:ibo',
  'It9-D7 (It9-C1-4): leader (including leader-who-is-deputy) cannot demote self to Contact (42501)');

select pg_temp.as_postgres();
delete from public.deputies where leader_id = 'uc_i10_grd' and deputy_id = 'ucl';
update public.people set sponsor_id = null where id in ('ucl', 'ucx');

-- ---------------------------------------------------------------------------
-- 16H. It9-D8: Eliminate FK existence oracles on people.added_by, contacts.by_id, & activity.actor_id
-- ---------------------------------------------------------------------------
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);

-- 14: It9-D8 (It9-C2-2 people.added_by): INSERT stamps v_me (Contact & Tier-1) and UPDATE locks old.added_by (even for Candidate Cal) with zero 23503 oracle
select is(
  pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, added_by) values ('uc_i10_ab_c', 'ucw', 'Stamp C', 'contact', 'ucl', 'ucl', 'ucz1')$$) || ':' ||
  pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, sponsor_id, added_by) values ('uc_i10_ab_t', 'ucw', 'Stamp T', 'apprentice', 'ucl', 'no_such_fk_99')$$) || ':' ||
  pg_temp.q($$select added_by from public.people where id = 'uc_i10_ab_c'$$) || ':' ||
  pg_temp.q($$select added_by from public.people where id = 'uc_i10_ab_t'$$) || '|' ||
  pg_temp.run_as(6, $$update public.people set added_by = 'ucz1' where id = 'ucc'$$) || ':' ||
  pg_temp.run_as(6, $$update public.people set added_by = 'uc_c1' where id = 'ucc'$$) || ':' ||
  pg_temp.run_as(6, $$update public.people set added_by = 'no_such_fk_99' where id = 'ucc'$$) || ':' ||
  pg_temp.q($$select coalesce(added_by, 'NULL') from public.people where id = 'ucc'$$),
  'rows=1:rows=1:ucl:ucl|rows=1:rows=1:rows=1:NULL',
  'It9-D8 (It9-C2-2): people.added_by stamped to v_me on INSERT and locked to old.added_by on UPDATE (zero 23503 oracle across cross-ws/private/nonexistent)');

-- 15: It9-D8 (It9-C2-2 contacts.by_id UPDATE & activity.actor_id INSERT): uniform 42501 on cross-ws, hidden private Contact, & nonexistent IDs
select pg_temp.as_postgres();
insert into public.contacts (id, workspace_id, person_id, by_id, date, source, note)
values ('uc-i10-chk', 'ucw', 'ucd', 'ucl', (select today from uct), 'manual', 'ok');
select is(
  pg_temp.try_as(1, $$update public.contacts set by_id = 'ucz1' where id = 'uc-i10-chk'$$) || ':' ||
  pg_temp.try_as(1, $$update public.contacts set by_id = 'uc_c1' where id = 'uc-i10-chk'$$) || ':' ||
  pg_temp.try_as(1, $$update public.contacts set by_id = 'no_such_fk_99' where id = 'uc-i10-chk'$$) || ':' ||
  pg_temp.try_as(1, $$update public.contacts set by_id = 'ucd' where id = 'uc-i10-chk'$$) || '|' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary) values ('uc-i10-a1', 'ucw', 'Spoof', 'ucz1', 'person', 'ucd', 'ucd', 'note', 'xws')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary) values ('uc-i10-a2', 'ucw', 'Spoof', 'uc_c1', 'person', 'ucd', 'ucd', 'note', 'priv')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary) values ('uc-i10-a3', 'ucw', 'Spoof', 'no_such_fk_99', 'person', 'ucd', 'ucd', 'note', 'bogus')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary) values ('uc-i10-a4', 'ucw', 'Lena', 'ucl', 'person', 'ucd', 'ucd', 'note', 'ok')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.activity (id, workspace_id, actor_name, actor_id, entity_type, entity_id, related_person_id, kind, summary) values ('uc-i10-a5', 'ucw', 'Lena', null, 'person', 'ucd', 'ucd', 'note', 'ok null')$$),
  '42501:42501:42501:rows=1|42501:42501:42501:rows=1:rows=1',
  'It9-D8 (It9-C2-2): contacts.by_id UPDATE & activity.actor_id INSERT reject cross-ws/private/nonexistent with uniform 42501 while allowing valid writes');

-- ---------------------------------------------------------------------------
-- 16I. It9-D9: Scope 5 SECURITY DEFINER direct-RPC helpers to workspace + visibility
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_i10_xwc', 'ucz', 'Other WS Cont', 'contact', 'ucz1', 'ucz1');
insert into public.customer_moves (id, workspace_id, entry_id, owner_id, to_column, band, moved_at, moved_by) values
  ('uc-i10-cm-priv', 'ucw', 'uc_c1',      'uca',  'contact', 'contact', now(), 'uca'),
  ('uc-i10-cm-xws',  'ucz', 'uc_i10_xwc', 'ucz1', 'contact', 'contact', now(), 'ucz1'),
  ('uc-i10-cm-vis',  'ucw', 'uc_i10_ab_c','ucl',  'contact', 'contact', now(), 'ucl');
insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, to_column, milestone, moved_at, moved_by) values
  ('uc-i10-pm-priv', 'ucw', 'uc_p1',      'uca',  'contact', 'contact', now(), 'uca'),
  ('uc-i10-pm-xws',  'ucz', 'uc_i10_xwc', 'ucz1', 'contact', 'contact', now(), 'ucz1'),
  ('uc-i10-pm-vis',  'ucw', 'uc_i10_ab_c','ucl',  'contact', 'contact', now(), 'ucl');

-- 16: It9-D9 (It9-C2-3): can_own_list, person_workspace, & has_paid hide cross-workspace & private Contacts while preserving Tier-1, service_role, & blocking anon
select pg_temp.as_login(1);
select is(
  app_private.can_own_list('ucz1')::text || ':' ||
  app_private.can_own_list('ucx')::text || ':' ||
  coalesce(app_private.person_workspace('uc_c1'), 'NULL') || ':' ||
  coalesce(app_private.person_workspace('ucx'), 'NULL') || ':' ||
  app_private.has_paid('uc-it9-sca', 'uc_it8_vw_c')::text || ':' ||
  app_private.has_paid('uc-it9-sca', 'ucx')::text || '|' ||
  (select app_private.has_paid('uc-it9-sca', 'uc_it8_vw_c')::text from (select pg_temp.as_login(5)) x) || ':' ||
  (select app_private.can_own_list('ucz1')::text || ':' || coalesce(app_private.person_workspace('uc_c1'), 'NULL') || ':' || app_private.has_paid('uc-it9-sca', 'uc_it8_vw_c')::text
     from (select pg_temp.as_postgres(), set_config('role', 'service_role', true), set_config('request.jwt.claims', '', true)) sr) || '|' ||
  (select pg_temp.try($$select app_private.can_own_list('uca')$$) || ':' || pg_temp.try($$select app_private.has_paid('uc-it9-sca', 'ucx')$$)
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an),
  'false:true:NULL:ucw:false:true|false:true:ucw:true|42501:42501',
  'It9-D9 (It9-C2-3): can_own_list, person_workspace, & has_paid scope to workspace+visibility, preserve Tier-1/service_role, and refuse anon');

-- 17: It9-D9 (It9-C2-3): customer_move_is_latest & pipeline_move_is_latest hide private-Contact & cross-workspace moves while returning true for visible latest moves
select pg_temp.as_login(1);
select is(
  app_private.customer_move_is_latest('uc-i10-cm-priv')::text || ':' ||
  app_private.customer_move_is_latest('uc-i10-cm-xws')::text || ':' ||
  app_private.customer_move_is_latest('uc-i10-cm-vis')::text || '|' ||
  app_private.pipeline_move_is_latest('uc-i10-pm-priv')::text || ':' ||
  app_private.pipeline_move_is_latest('uc-i10-pm-xws')::text || ':' ||
  app_private.pipeline_move_is_latest('uc-i10-pm-vis')::text || '|' ||
  (select app_private.customer_move_is_latest('uc-i10-cm-xws')::text || ':' || app_private.pipeline_move_is_latest('uc-i10-pm-xws')::text
     from (select pg_temp.as_postgres(), set_config('role', 'service_role', true), set_config('request.jwt.claims', '', true)) sr),
  'false:false:true|false:false:true|true:true',
  'It9-D9 (It9-C2-3): customer_move_is_latest & pipeline_move_is_latest hide private-Contact & cross-workspace moves and preserve visible/service callers');

-- 18: It9-D9 (It9-C2-3): blocks, stat_requests, & stat_shares reject hidden private Contact with uniform 42501 while preserving crossline Tier-1
select is(
  pg_temp.try_as(1, $$insert into public.blocks (blocker_id, blocked_id) values ('ucl', 'uc_c1')$$) || ':' ||
  pg_temp.try_as(5, $$insert into public.stat_requests (id, workspace_id, requester_id, owner_id, status) values ('uc-i10-sr1', 'ucw', 'ucx', 'uc_c1', 'pending')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.stat_shares (owner_id, viewer_id) values ('ucl', 'uc_c1')$$) || '|' ||
  pg_temp.try_as(1, $$insert into public.blocks (blocker_id, blocked_id) values ('ucl', 'ucx')$$) || ':' ||
  pg_temp.try_as(5, $$insert into public.stat_requests (id, workspace_id, requester_id, owner_id, status) values ('uc-i10-sr2', 'ucw', 'ucx', 'ucb', 'pending')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.stat_shares (owner_id, viewer_id) values ('ucl', 'ucx')$$),
  '42501:42501:42501|rows=1:rows=1:rows=1',
  'It9-D9 (It9-C2-3): blocks, stat_requests, & stat_shares refuse hidden private Contact (42501) while preserving crossline Tier-1');

-- 19: It9-D9 catalog lock on all 5 redefined SECURITY DEFINER helpers
select pg_temp.as_postgres();
select is(
  (select count(*)::text
     from pg_proc p
     join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'app_private'
      and p.proname in ('can_own_list', 'person_workspace', 'has_paid', 'customer_move_is_latest', 'pipeline_move_is_latest')
      and p.prosecdef
      and coalesce(array_to_string(p.proconfig, ','), '') = 'search_path=""'
      and not has_function_privilege('public', p.oid, 'execute')
      and not has_function_privilege('anon', p.oid, 'execute')
      and has_function_privilege('authenticated', p.oid, 'execute')
      and not exists (
        select 1 from pg_proc q join pg_namespace r on r.oid = q.pronamespace
        where r.nspname = 'public' and q.proname = p.proname
      )),
  '5',
  'It9-D9: all 5 scoped definers live only in app_private, retain empty search_path, and deny anonymous execute');

-- ---------------------------------------------------------------------------
-- 16J. It9-D10: can_invite_person() blocks archived prospects
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at, archived_by)
values ('uc_i10_archp', 'ucw', 'Archived Prosp', 'prospect', 'ucl', 'ucl', now(), 'ucl');

-- 20: It9-D10: archived prospect cannot be invited (can_invite_person=false, INSERT invites=42501); restoring re-enables invite
select pg_temp.as_login(1);
with pre as (
  select public.can_invite_person('uc_i10_archp')::text as pre_can,
         pg_temp.try_as(1, $$insert into public.invites (person_id, email) values ('uc_i10_archp', 'archp@demo.test')$$) as pre_ins,
         pg_temp.run_as(1, $$update public.people set archived_at = null where id = 'uc_i10_archp'$$) as restored
)
select is(
  pre.pre_can || ':' || pre.pre_ins || ':' || pre.restored || ':' ||
  (select pg_temp.try_as(1, $$insert into public.invites (person_id, email) values ('uc_i10_archp', 'archp@demo.test')$$)),
  'false:42501:rows=1:rows=1',
  'It9-D10: can_invite_person() refuses archived prospects (42501 on invites INSERT) and re-enables after restore')
  from pre;

-- ===========================================================================
-- SECTION 17: Iteration 11 Hardening Regressions (It10-D1..It10-D6)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 17A. It10-D1: can_undo_pipeline_move() mo_chain removal, sibling re-sponsor,
--      & sales.person_id buyer undo
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i11_sam',    'ucw', 'Sam Sibling',    'apprentice', 'ucl',        null,         (select today - 40 from uct)),
  ('uc_i11_carl',   'ucw', 'Carl Child',     'apprentice', 'uca',        null,         (select today - 30 from uct)),
  ('uc_i11_mc1',    'ucw', 'MoChain ReSp',   'customer',   'uca',        'uca',        null),
  ('uc_i11_mc2',    'ucw', 'MoChain NoReSp', 'customer',   'uca',        'uca',        null),
  ('uc_i11_mc2d',   'ucw', 'MoChain Dee',    'customer',   'uca',        'uca',        null),
  ('uc_i11_c_ok',   'ucw', 'Carl Own Prosp', 'prospect',   'uc_i11_carl','uc_i11_carl',null),
  ('uc_i11_sib',    'ucw', 'Sibling Steal',  'customer',   'uca',        'uca',        null),
  ('uc_i11_buy',    'ucw', 'Buyer Undo',     'prospect',   'uc_i11_sam', 'uc_i11_sam', null),
  ('uc_i11_slf',    'ucw', 'SelfInj Undo',   'prospect',   'uca',        'uca',        null);

insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_i11_mc1',  'ucw', 'contact'),
  ('uc_i11_mc2',  'ucw', 'contact'),
  ('uc_i11_mc2d', 'ucw', 'contact'),
  ('uc_i11_sib',  'ucw', 'contact');
insert into public.customer_moves (id, workspace_id, entry_id, owner_id, to_column, band, moved_at, moved_by) values
  ('uc-i11-cm-mc1',  'ucw', 'uc_i11_mc1',  'uca', 'contact', 'contact', now() - interval '2 hours', 'uca'),
  ('uc-i11-cm-mc2',  'ucw', 'uc_i11_mc2',  'uca', 'contact', 'contact', now() - interval '2 hours', 'uca'),
  ('uc-i11-cm-mc2d', 'ucw', 'uc_i11_mc2d', 'uca', 'contact', 'contact', now() - interval '2 hours', 'uca'),
  ('uc-i11-cm-sib',  'ucw', 'uc_i11_sib',  'uca', 'contact', 'contact', now() - interval '2 hours', 'uca');
insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-i11-cn-mc1',  'ucw', 'uc_i11_mc1',  'uca', 'SECRET MC1 NOTE'),
  ('uc-i11-cn-mc2',  'ucw', 'uc_i11_mc2',  'uca', 'SECRET MC2 NOTE'),
  ('uc-i11-cn-mc2d', 'ucw', 'uc_i11_mc2d', 'uca', 'SECRET MC2D NOTE'),
  ('uc-i11-cn-sib',  'ucw', 'uc_i11_sib',  'uca', 'SECRET SIB NOTE');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i11-s-buy', 'ucw', 'uc_i11_buy', 'uca', 'Totals Buyer Pack', date '2026-07-01', 120, 40);

-- T1 (open): transfer mc1/mc2/mc2d to Carl (child of Alex) & register; register Carl's pure prospect; register sib & re-sponsor to Sam; register buy under Sam; register slf & re-sponsor to Lena + log Lena sale
select pg_temp.run_as(1, $$update public.people set owner_id = 'uc_i11_carl', sponsor_id = 'uc_i11_carl' where id in ('uc_i11_mc1', 'uc_i11_mc2', 'uc_i11_mc2d')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i11_mc1',  'registered', 'uc-i11-mv-mc1')$$);
select pg_temp.run_as(1, $$update public.people set sponsor_id = 'uca' where id = 'uc_i11_mc1'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i11_mc2',  'registered', 'uc-i11-mv-mc2')$$);
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_i11_mc2d', 'registered', 'uc-i11-mv-mc2d')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i11_c_ok', 'registered', 'uc-i11-mv-cok')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i11_sib',  'registered', 'uc-i11-mv-sib')$$);
select pg_temp.run_as(1, $$update public.people set sponsor_id = 'uc_i11_sam' where id = 'uc_i11_sib'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i11_buy',  'registered', 'uc-i11-mv-buy')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i11_slf',  'registered', 'uc-i11-mv-slf')$$);
select pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl', ditto_since = date '2026-07-02', monthly_volume = 500 where id = 'uc_i11_slf'$$);

-- 1: It10-D1 (It10-R2-1 / W10-1A-i/ii/iv): mo_chain ancestor Alex NOT exempted on Carl's moves; Lena & Dee blocked while Carl's pure prospect undo succeeds
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  (select public.can_undo_pipeline_move('uc-i11-mv-mc1')::text || ':' || public.can_undo_pipeline_move('uc-i11-mv-mc2')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i11-mv-mc1'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i11-mv-mc2'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-i11-cn-mc2'$$)) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i11_mc2'$$) || '|' ||
  (select public.can_undo_pipeline_move('uc-i11-mv-mc2d')::text from (select pg_temp.as_login(4)) d) || ':' ||
  pg_temp.run_as(4, $$delete from public.pipeline_moves where id = 'uc-i11-mv-mc2d'$$) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.card_notes where id = 'uc-i11-cn-mc2d'$$)) || '|' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i11-mv-cok'$$),
  'false:false:rows=0:rows=0:rows=0:rows=0|false:rows=0:rows=0|rows=1',
  'It10-D1 (It10-R2-1 / W10-1A): ancestor Alex is not exempted via mo_chain for Lena or Dee; Carl pure prospect undo still succeeds');

-- 2: It10-D1 (W10-1A-iii & W10-1C): sibling re-sponsor steal, totals_only buyer sale undo, & self-sponsor ditto/vol injection all blocked
select is(
  (select public.can_undo_pipeline_move('uc-i11-mv-sib')::text || ':' ||
          public.can_undo_pipeline_move('uc-i11-mv-buy')::text || ':' ||
          public.can_undo_pipeline_move('uc-i11-mv-slf')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i11-mv-sib'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i11-mv-buy'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i11-mv-slf'$$),
  'false:false:false:rows=0:rows=0:rows=0',
  'It10-D1 (W10-1A-iii & W10-1C): sibling re-sponsor steal, restricted-seller buyer undo, & self-sponsor ditto/vol injection all fail closed');

-- ---------------------------------------------------------------------------
-- 17B. It10-D2: Crossline deputy non-strict upline_privacy no-oracle & no-DoS
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');
update public.people set sponsor_id = 'uc_i10_grd' where id in ('ucl', 'ucx');
insert into public.deputies (workspace_id, leader_id, deputy_id, added_by)
values ('ucw', 'uc_i10_grd', 'ucx', 'uc_i10_grd');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, added_by, business_start_date) values
  ('uc_i11_d2_t1',   'ucw', 'D2 Open T1',     'apprentice', 'ucl',          null,          'ucx', (select today - 15 from uct)),
  ('uc_i11_d2_str',  'ucw', 'D2 Strict XL',   'apprentice', 'ucl',          null,          null,  (select today - 15 from uct)),
  ('uc_i11_d2_par',  'ucw', 'D2 Open Par',    'contact',    'ucl',          'ucl',         null,  null),
  ('uc_i11_d2_kid',  'ucw', 'D2 Open Kid',    'contact',    'uc_i11_d2_par','uc_i11_d2_par','ucx',null),
  ('uc_i11_d2_reg',  'ucw', 'D2 Open Reg',    'prospect',   'uc_i11_sam',   'uc_i11_sam',  null,  null);

-- Crossline deputy Xavier leaves helpful notes/tasks on Lena's open people, plus strict cancel on d2_str
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i11_d2_reg', 'registered', 'uc-i11-mv-d2reg')$$);
select pg_temp.run_as(5, $$insert into public.card_notes (id, workspace_id, person_id, author_id, body) values ('uc-i11-cn-d2t1', 'ucw', 'uc_i11_d2_t1', 'ucx', 'Deputy note')$$);
select pg_temp.run_as(5, $$insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values ('uc-i11-cn-d2k', 'ucw', 'uc_i11_d2_kid', 'ucx', 'Deputy kid note')$$);
select pg_temp.run_as(5, $$insert into public.card_notes (id, workspace_id, person_id, author_id, body) values ('uc-i11-cn-d2r', 'ucw', 'uc_i11_d2_reg', 'ucx', 'Deputy reg note')$$);
select pg_temp.as_postgres();
insert into public.pipeline_step_cancellations (id, workspace_id, board, card_id, owner_id, column_id, reason, cancelled_by)
values ('uc-i11-sc-d2str', 'ucw', 'recruiting', 'uc_i11_d2_str', 'ucx', 'first_meeting', 'no_show', 'ucx');

-- 3: It10-D2 (W10-2A): crossline deputy Xavier enabling upline_privacy does NOT leak or DoS Lena across any of the 4 helpers, while strict crossline cancel STILL fails closed
with pre as (
  select (select public.move_owners_all_editable('uc_i11_d2_t1')::text || ':' ||
                 public.can_delete_team_member('uc_i11_d2_t1')::text || ':' ||
                 public.can_assign_contact_owner('uc_i11_d2_par', 'contact', 'uc_i11_sam')::text || ':' ||
                 public.can_undo_pipeline_move('uc-i11-mv-d2reg')::text
            from (select pg_temp.as_login(1)) l) as before_4,
         pg_temp.run_as(5, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'ucx'$$) as set_priv
)
select is(
  pre.before_4 || '|' || pre.set_priv || '|' ||
  pg_temp.run_as(1, $$select 1 from public.upline_privacy where person_id = 'ucx'$$) || ':' ||
  (select public.move_owners_all_editable('uc_i11_d2_t1')::text || ':' ||
          public.can_delete_team_member('uc_i11_d2_t1')::text || ':' ||
          public.can_assign_contact_owner('uc_i11_d2_par', 'contact', 'uc_i11_sam')::text || ':' ||
          public.can_undo_pipeline_move('uc-i11-mv-d2reg')::text || ':' ||
          public.move_owners_all_editable('uc_i11_d2_str')::text
     from (select pg_temp.as_login(1)) l) || '|' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i11_d2_t1'$$),
  'true:true:true:true|rows=1|rows=0:true:true:true:true:false|rows=1',
  'It10-D2 (W10-2A): crossline deputy non-strict note/added_by causes zero privacy oracle or DoS across all 4 helpers while strict crossline cancel still fails closed')
  from pre;

select pg_temp.as_postgres();
delete from public.deputies where leader_id = 'uc_i10_grd' and deputy_id = 'ucx';
update public.people set sponsor_id = null where id in ('ucl', 'ucx');

-- ---------------------------------------------------------------------------
-- 17C. It10-D3: Contact self-transfer & st.depth = 0 protection
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', sales_access = 'detailed', recruiting_access = 'edit'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i11_open2',  'ucw', 'Open2 T1',       'apprentice', 'ucl',         null,          (select today - 30 from uct)),
  ('uc_i11_recp',   'ucw', 'RecPriv T1',     'apprentice', 'ucl',         null,          (select today - 30 from uct)),
  ('uc_i11_c1s',    'ucw', 'SelfXfer SaleP', 'contact',    'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_c2s',    'ucw', 'SelfXfer SaleC', 'customer',   'uc_i11_c1s',  'uc_i11_c1s',  null),
  ('uc_i11_c1p',    'ucw', 'SelfXfer PrivP', 'contact',    'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_c2p',    'ucw', 'SelfXfer PrivC', 'contact',    'uc_i11_c1p',  'uc_i11_c1p',  null),
  ('uc_i11_c3p',    'ucw', 'SelfXfer PrivG', 'contact',    'uc_i11_c2p',  'uc_i11_c2p',  null),
  ('uc_i11_c1n',    'ucw', 'SelfXfer NoteP', 'contact',    'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_c2n',    'ucw', 'SelfXfer NoteC', 'contact',    'uc_i11_c1n',  'uc_i11_c1n',  null),
  ('uc_i11_c_open', 'ucw', 'SelfXfer Open',  'contact',    'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_dp1',    'ucw', 'DemPriv1 D0',    'contact',    'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_dk1',    'ucw', 'DemKid1 Plain',  'contact',    'uc_i11_dp1',  'uc_i11_dp1',  null),
  ('uc_i11_dp2',    'ucw', 'DemPriv2 D0',    'contact',    'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_dk2',    'ucw', 'DemKid2 Prosp',  'prospect',   'uc_i11_dp2',  'uc_i11_dp2',  null),
  ('uc_i11_kas',    'ucw', 'KAlexSale D0',   'customer',   'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_map',    'ucw', 'MAlexProv D0',   'contact',    'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_csel',   'ucw', 'CSeller D0',     'contact',    'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i11_abuy',   'ucw', 'AlexBuyer D0',   'customer',   'uca',         'uca',         null);

insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values
  ('uc_i11_recp', 'ucw', 'edit',    'private', 'detailed'),
  ('uc_i11_c2p',  'ucw', 'private', 'private', 'totals_only'),
  ('uc_i11_dp1',  'ucw', 'private', 'private', 'totals_only'),
  ('uc_i11_dp2',  'ucw', 'private', 'private', 'totals_only');
insert into public.pipeline_cards (person_id, workspace_id, column_id) values ('uc_i11_dk2', 'ucw', 'first_meeting');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i11-s-c2s',  'ucw', 'uc_i11_c2s',  'uca',         'Hidden C2 Pack', date '2026-07-05', 100, 50),
  ('uc-i11-s-kas',  'ucw', 'uc_i11_kas',  'uca',         'Hidden D0 Pack', date '2026-07-06', 100, 50),
  ('uc-i11-s-csel', 'ucw', 'uc_i11_abuy', 'uc_i11_csel', 'Seller D0 Pack', date '2026-07-07', 100, 50);
insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-i11-cn-c2n', 'ucw', 'uc_i11_c2n', 'uca', 'Hidden C2 Note'),
  ('uc-i11-cn-map', 'ucw', 'uc_i11_map', 'uca', 'Hidden D0 Note');

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);

-- 4: It10-D3 (It10-C2-1 self-transfer): transferring Contact subtree carrying restricted sale/privacy/note to self (ucl) raises 42501; open self-transfer & same-owner edit succeed
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i11_c1s'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i11_c1p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i11_c1n'$$) || '|' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i11_c_open'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set notes = 'Same-owner edit ok' where id = 'uc_i11_dp1'$$),
  '42501:42501:42501|rows=1:rows=1',
  'It10-D3 (It10-C2-1): Contact self-transfer enforces subtree privacy/sales/provenance (42501) while open self-transfer & same-owner edit succeed');

-- 5: It10-D3 (It10-C2-1 depth=0 DemPriv & 0-bit DemKid oracle): hidden DemKid yields 0 visible rows & uniform false on both dp1/dp2; transfer to Open2 & self raises 42501
select pg_temp.as_login(1);
select is(
  (select count(*)::text from public.people where id in ('uc_i11_dk1', 'uc_i11_dk2')) || ':' ||
  public.can_assign_contact_owner('uc_i11_dp1', 'contact', 'uc_i11_recp')::text || ':' ||
  public.can_assign_contact_owner('uc_i11_dp2', 'contact', 'uc_i11_recp')::text || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uc_i11_open2', sponsor_id = 'uc_i11_open2' where id = 'uc_i11_dp1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl',          sponsor_id = 'ucl'          where id = 'uc_i11_dp1'$$),
  '0:false:false:42501:42501',
  'It10-D3 (It10-C2-1): depth=0 own upline_privacy blocks DemPriv transfer (Open2 & self) and gives 0-bit oracle on hidden DemKid');

-- 6: It10-D3 (It10-C2-1 depth=0 KAlexSale, MAlexProv, & CSeller): all 3 return false & raise 42501 on transfer to Open2 or self
select pg_temp.as_login(1);
select is(
  public.can_assign_contact_owner('uc_i11_kas',  'customer', 'uc_i11_open2')::text || ':' ||
  public.can_assign_contact_owner('uc_i11_map',  'contact',  'uc_i11_open2')::text || ':' ||
  public.can_assign_contact_owner('uc_i11_csel', 'contact',  'uc_i11_open2')::text || '|' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uc_i11_open2', sponsor_id = 'uc_i11_open2' where id = 'uc_i11_kas'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl',          sponsor_id = 'ucl'          where id = 'uc_i11_kas'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uc_i11_open2', sponsor_id = 'uc_i11_open2' where id = 'uc_i11_map'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'ucl',          sponsor_id = 'ucl'          where id = 'uc_i11_map'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uc_i11_open2', sponsor_id = 'uc_i11_open2' where id = 'uc_i11_csel'$$),
  'false:false:false|42501:42501:42501:42501:42501',
  'It10-D3 (It10-C2-1): depth=0 restricted-seller sale, provenance, & unwritable-buyer seller Contact all fail closed on Open2 & self transfer');

-- ---------------------------------------------------------------------------
-- 17D. It10-D4: FK existence oracles on card_tasks.done_by INSERT & attendances.helper_id
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
values ('uc_i11_tkp', 'ucw', 'Lena Task Prosp', 'prospect', 'ucl', 'ucl');
insert into public.events (id, workspace_id, name, date, category_id, created_by)
values ('uc_i11_ev', 'ucw', 'Helper Oracle Event', (select today + 5 from uct), 'uc-cat', 'ucl');

-- 7: It10-D4 (It10-C2-2 card_tasks.done_by INSERT): client INSERT with done=true always stamps done_by=v_me (0-bit oracle); service INSERT preserves null
insert into public.card_tasks (id, workspace_id, person_id, title, done, done_at, done_by)
values ('uc-i11-tk-svc', 'ucw', 'uc_i11_tkp', 'Svc Done', true, now(), null);

select is(
  pg_temp.run_as(1, $$insert into public.card_tasks (id, workspace_id, person_id, title, done, done_by) values ('uc-i11-tk-xws', 'ucw', 'uc_i11_tkp', 'Cross-WS', true, 'ucz1')$$) || ':' ||
  pg_temp.run_as(1, $$insert into public.card_tasks (id, workspace_id, person_id, title, done, done_by) values ('uc-i11-tk-prv', 'ucw', 'uc_i11_tkp', 'Private',  true, 'uc_c1')$$) || ':' ||
  pg_temp.run_as(1, $$insert into public.card_tasks (id, workspace_id, person_id, title, done, done_by) values ('uc-i11-tk-bog', 'ucw', 'uc_i11_tkp', 'Bogus',    true, 'no_such_fk_11')$$) || ':' ||
  pg_temp.q($$select string_agg(done_by, ',' order by id) from public.card_tasks where id in ('uc-i11-tk-xws', 'uc-i11-tk-prv', 'uc-i11-tk-bog')$$) || '|' ||
  pg_temp.q($$select coalesce(done_by, 'NULL') from public.card_tasks where id = 'uc-i11-tk-svc'$$),
  'rows=1:rows=1:rows=1:ucl,ucl,ucl|NULL',
  'It10-D4 (It10-C2-2): card_tasks INSERT with done=true stamps done_by=v_me for clients (0-bit oracle) and preserves service inserts');

-- 8: It10-D4 (It10-C2-2 attendances.helper_id INSERT/UPDATE): uniform 42501 for cross-ws, hidden private Contact, & bogus IDs (Candidate Cal & Leader Lena); valid helpers succeed
select is(
  pg_temp.try_as(6, $$insert into public.attendances (id, workspace_id, event_id, person_id, helper_id) values ('uc-i11-a1', 'ucw', 'uc_i11_ev', 'ucc', 'ucz1')$$) || ':' ||
  pg_temp.try_as(6, $$insert into public.attendances (id, workspace_id, event_id, person_id, helper_id) values ('uc-i11-a2', 'ucw', 'uc_i11_ev', 'ucc', 'uc_c1')$$) || ':' ||
  pg_temp.try_as(6, $$insert into public.attendances (id, workspace_id, event_id, person_id, helper_id) values ('uc-i11-a3', 'ucw', 'uc_i11_ev', 'ucc', 'no_such_fk_11')$$) || ':' ||
  pg_temp.run_as(6, $$insert into public.attendances (id, workspace_id, event_id, person_id, helper_id) values ('uc-i11-a4', 'ucw', 'uc_i11_ev', 'ucc', null)$$) || ':' ||
  pg_temp.try_as(6, $$update public.attendances set helper_id = 'ucz1'          where id = 'uc-i11-a4'$$) || ':' ||
  pg_temp.try_as(6, $$update public.attendances set helper_id = 'uc_c1'         where id = 'uc-i11-a4'$$) || ':' ||
  pg_temp.try_as(6, $$update public.attendances set helper_id = 'no_such_fk_11' where id = 'uc-i11-a4'$$) || ':' ||
  pg_temp.run_as(6, $$update public.attendances set helper_id = 'ucl'           where id = 'uc-i11-a4'$$) || '|' ||
  pg_temp.try_as(1, $$insert into public.attendances (id, workspace_id, event_id, person_id, helper_id) values ('uc-i11-a5', 'ucw', 'uc_i11_ev', 'ucd', 'uc_c1')$$) || ':' ||
  pg_temp.run_as(1, $$insert into public.attendances (id, workspace_id, event_id, person_id, helper_id) values ('uc-i11-a6', 'ucw', 'uc_i11_ev', 'ucd', 'ucx')$$),
  '42501:42501:42501:rows=1:42501:42501:42501:rows=1|42501:rows=1',
  'It10-D4 (It10-C2-2): attendances.helper_id INSERT/UPDATE rejects cross-ws/private/bogus with uniform 42501 while preserving NULL & same-workspace Tier-1 helpers');

-- ---------------------------------------------------------------------------
-- 17E. It10-D5: ditto_since & monthly_volume on INSERT, 2-step, 1-step, & subtree transfer
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, ditto_since, monthly_volume, business_start_date) values
  ('uc_i11_dv_2s',  'ucw', 'DV 2Step',     'prospect',   'ucl',         'ucl',         date '2026-02-02', 888,  null),
  ('uc_i11_dv_1s',  'ucw', 'DV 1Step',     'prospect',   'ucl',         'ucl',         null,              null, null),
  ('uc_i11_dv_sp',  'ucw', 'DV SubPar',    'prospect',   'ucl',         'ucl',         null,              null, null),
  ('uc_i11_dv_sk',  'ucw', 'DV SubKid',    'prospect',   'uc_i11_dv_sp','uc_i11_dv_sp',date '2026-02-04', 444,  null),
  ('uc_i11_dv_t1',  'ucw', 'DV DemT1',     'apprentice', 'ucl',         null,          null,              null, (select today - 10 from uct));

-- 9: It10-D5 (It10-C1-3 INSERT): under contacts=private & view (with recruiting=edit), INSERT prospect with ditto_since/monthly_volume raises 42501 (1-hop, 2-hop, Dee); plain prospect succeeds; visible non-Tier-1 preserves 23514
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, ditto_since, monthly_volume) values ('uc_i11_dvi1', 'ucw', 'DVI 1', 'prospect', 'uca', 'uca', date '2026-02-01', 999)$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, monthly_volume) values ('uc_i11_dvi2', 'ucw', 'DVI 2', 'prospect', 'uc_i11_carl', 'uc_i11_carl', 500)$$) || ':' ||
  pg_temp.try_as(4, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, ditto_since) values ('uc_i11_dvi3', 'ucw', 'DVI 3', 'prospect', 'uca', 'uca', date '2026-02-01')$$) || ':' ||
  pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values ('uc_i11_dvi_ok', 'ucw', 'DVI Clean', 'prospect', 'uca', 'uca')$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, ditto_since) values ('uc_i11_dvi_nt', 'ucw', 'DVI NonT1', 'prospect', 'uc_i11_tkp', 'uc_i11_tkp', date '2026-02-01')$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, ditto_since) values ('uc_i11_dvi4', 'ucw', 'DVI 4', 'prospect', 'uca', 'uca', date '2026-02-01')$$),
  '42501:42501:42501:rows=1:23514|rows=1:42501',
  'It10-D5 (It10-C1-3 INSERT): prospect INSERT with ditto_since/monthly_volume raises 42501 under contacts=private/view (1-hop, 2-hop, Dee) while clean prospect succeeds & non-Tier-1 keeps 23514');

-- 10: It10-D5 (It10-C1-3 transfers): 2-step, 1-step, subtree-descendant, & demote+set all raise 42501 under contacts=private/view and succeed when open
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i11_dv_2s'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca', ditto_since = date '2026-02-03', monthly_volume = 777 where id = 'uc_i11_dv_1s'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i11_dv_sp'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect', owner_id = 'uca', sponsor_id = 'uca', monthly_volume = 333 where id = 'uc_i11_dv_t1'$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca', ditto_since = date '2026-02-03' where id = 'uc_i11_dv_1s'$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca', ditto_since = date '2026-02-03', monthly_volume = 777 where id = 'uc_i11_dv_1s'$$),
  '42501:42501:42501:42501|rows=1:42501|rows=1:rows=1',
  'It10-D5 (It10-C1-3 transfers): 2-step, 1-step, subtree, & demote+set ditto_since/monthly_volume transfers fail 42501 under contacts=private/view and succeed when open');

-- ---------------------------------------------------------------------------
-- 17F. It10-D6: Archive withdraws pending invites & accept_invite() rejects archived targets
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
values ('uc_i11_inv1', 'ucw', 'Archive Invite Prosp', 'prospect', 'ucl', 'ucl');
insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at)
values ('00000000-0000-0000-0000-000000000000', pg_temp.login(8), 'authenticated', 'authenticated', 'i11inv@demo.test', now());

-- 11: It10-D6 (It10-C2-3): archiving a Contact automatically withdraws pending unused invites
select is(
  pg_temp.run_as(1, $$insert into public.invites (id, workspace_id, token, person_id, email) values ('uc-i11-inv-a', 'ucw', 'tok-uc-i11-a', 'uc_i11_inv1', 'i11inv@demo.test')$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.invites where person_id = 'uc_i11_inv1' and used_at is null$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set archived_at = now() where id = 'uc_i11_inv1'$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.invites where person_id = 'uc_i11_inv1' and used_at is null$$),
  'rows=1:1:rows=1:0',
  'It10-D6 (It10-C2-3): archiving a Contact withdraws pending unused invites via people_withdraw_invites trigger');

-- 12: It10-D6 (It10-C2-3): accept_invite() rejects service-inserted invite for archived target (P0002, zero login); restore + re-invite succeeds; catalog security locked
select pg_temp.as_postgres();
insert into public.invites (id, workspace_id, token, person_id, sponsor_person_id, stage, name, email, created_by)
values ('uc-i11-inv-svc', 'ucw', 'tok-uc-i11-svc', 'uc_i11_inv1', 'ucl', 'prospect', 'Archive Invite Prosp', 'i11inv@demo.test', 'ucl');

select is(
  pg_temp.try_as(8, $$select public.accept_invite('tok-uc-i11-svc')$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.members where person_id = 'uc_i11_inv1' and user_id is not null$$) || '|' ||
  pg_temp.run_as(1, $$update public.people set archived_at = null where id = 'uc_i11_inv1'$$) || ':' ||
  pg_temp.run_as(1, $$insert into public.invites (id, workspace_id, token, person_id, email) values ('uc-i11-inv-b', 'ucw', 'tok-uc-i11-b', 'uc_i11_inv1', 'i11inv@demo.test')$$) || ':' ||
  (select public.accept_invite('tok-uc-i11-b') from (select pg_temp.as_login(8)) u) || ':' ||
  pg_temp.q($$select count(*)::text from public.members where person_id = 'uc_i11_inv1' and user_id = pg_temp.login(8)$$) || '|' ||
  pg_temp.q($$select p.prosecdef::text || ':' || coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
                     has_function_privilege('public', p.oid, 'execute')::text || ':' ||
                     has_function_privilege('anon', p.oid, 'execute')::text || ':' ||
                     has_function_privilege('authenticated', p.oid, 'execute')::text
                from pg_proc p join pg_namespace n on n.oid = p.pronamespace
               where n.nspname = 'public' and p.proname = 'accept_invite'$$),
  'P0002:0|rows=1:rows=1:uc_i11_inv1:1|true:search_path="":false:false:true',
  'It10-D6 (It10-C2-3): accept_invite() rejects archived targets with P0002, succeeds after restore, and preserves SECURITY DEFINER / authenticated-only catalog grants');

-- ===========================================================================
-- SECTION 18: Iteration 12 Hardening Regressions (It11-D1..It11-D5)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 18A. It11-D1 (W11-1A): Tier-1 ditto_since/monthly_volume guard under privacy
--      + 1-step direct promote+mutate
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed'
 where person_id = 'uca';

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, ditto_since, monthly_volume) values
  ('uc_i12_dual', 'ucw', 'W11 Dual Cust',  'customer', 'uca',         'uca',         date '2026-01-01', 500),
  ('uc_i12_c2h',  'ucw', 'W11 Carl Prosp', 'prospect', 'uc_i11_carl', 'uc_i11_carl', null,              null),
  ('uc_i12_1sm',  'ucw', 'W11 1Step Mut',  'prospect', 'uca',         'uca',         null,              null);
insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_i12_dual', 'ucw', 'contact'),
  ('uc_i12_c2h',  'ucw', 'contact'),
  ('uc_i12_1sm',  'ucw', 'contact');

-- 1: It11-D1 (W11-1A private): register -> mutate/wipe ditto_since/monthly_volume blocked (42501) on scratch, dual-board customer, 2-hop Carl, & Dee; 1-step direct promote+mutate blocked (42501); clean undo still succeeds
select is(
  pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values ('uc_i12_scr', 'ucw', 'W11 Scratch', 'prospect', 'uca', 'uca')$$) || ':' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i12_scr',  'registered', 'uc-i12-mv-scr')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set ditto_since = date '2026-02-01', monthly_volume = 999 where id = 'uc_i12_scr'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set monthly_volume = 888 where id = 'uc_i12_scr'$$) || ':' ||
  pg_temp.q($$select coalesce(ditto_since::text, 'NULL') || '/' || coalesce(monthly_volume::text, 'NULL') from public.people where id = 'uc_i12_scr'$$) || '|' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i12_dual', 'registered', 'uc-i12-mv-dual')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set ditto_since = null, monthly_volume = 0 where id = 'uc_i12_dual'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set ditto_since = null where id = 'uc_i12_dual'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i12-mv-dual'$$) || ':' ||
  pg_temp.q($$select ditto_since::text || '/' || monthly_volume::text from public.people where id = 'uc_i12_dual'$$) || '|' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i12_c2h',  'registered', 'uc-i12-mv-c2h')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set ditto_since = date '2026-02-06', monthly_volume = 666 where id = 'uc_i12_c2h'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', ditto_since = date '2026-02-07', monthly_volume = 777 where id = 'uc_i12_1sm'$$),
  'rows=1:rows=1:42501:42501:NULL/NULL|rows=1:42501:42501:rows=1:2026-01-01/500.00|rows=1:42501:42501',
  'It11-D1 (W11-1A private): Tier-1 ditto_since/monthly_volume injection & wipe raise 42501 for Lena/Dee/2-hop Carl & 1-step direct promote+mutate while preserving dual-board undo');

-- 2: It11-D1 (W11-1A view + non-regression): contacts=view blocks Tier-1 ditto/vol & 1-step promote+mutate, while owner Alex under self-privacy & open-team Lena still succeed
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$update public.people set ditto_since = date '2026-02-02' where id = 'uc_i12_scr'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set monthly_volume = 444 where id = 'uc_i12_scr'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', monthly_volume = 333 where id = 'uc_i12_1sm'$$) || '|' ||
  pg_temp.run_as(2, $$update public.people set ditto_since = date '2026-02-09', monthly_volume = 125 where id = 'uc_i12_scr'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set monthly_volume = 250 where id = 'uc_i11_sam'$$),
  '42501:42501:42501|rows=1:rows=1',
  'It11-D1 (W11-1A view): Tier-1 ditto/vol & 1-step promote+mutate blocked under view-only while owner Alex & open-team upline Lena succeed');

-- ---------------------------------------------------------------------------
-- 18B. It11-D2 (W11-1C): Block forcible unarchive via move_pipeline_card('registered')
--      under contacts_access = 'private' | 'view' + 1-step promote+unarchive
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, archived_at, archived_by) values
  ('uc_i12_archp',    'ucw', 'W11 Arch Prosp',   'prospect', 'uca', 'uca', now(), 'uca'),
  ('uc_i12_arch_own', 'ucw', 'W11 Arch SelfPro', 'prospect', 'uca', 'uca', now(), 'uca');
insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_i12_archp',    'ucw', 'contact'),
  ('uc_i12_arch_own', 'ucw', 'contact');

-- 3: It11-D2 (W11-1C): move_pipeline_card(archived, 'registered') & 1-step direct promote+unarchive blocked (42501) under private & view; owner Alex & open upline Lena succeed
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i12_archp', 'registered', 'uc-i12-mv-ua1')$$) || ':' ||
  pg_temp.try_as(4, $$select public.move_pipeline_card('uc_i12_archp', 'registered', 'uc-i12-mv-ua2')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', archived_at = null where id = 'uc_i12_archp'$$) || ':' ||
  pg_temp.q($$select (archived_at is not null)::text || '/' || archived_by from public.people where id = 'uc_i12_archp'$$) || ':' ||
  (select public.can_invite_person('uc_i12_archp')::text from (select pg_temp.as_login(1)) l) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i12_archp', 'registered', 'uc-i12-mv-ua3')$$) || ':' ||
  pg_temp.try_as(4, $$select public.move_pipeline_card('uc_i12_archp', 'registered', 'uc-i12-mv-ua4')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice' where id = 'uc_i12_archp'$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i12_arch_own', 'registered', 'uc-i12-mv-ua-own')$$) || ':' ||
  pg_temp.q($$select biz_class || '/' || coalesce(archived_at::text, 'NULL') from public.people where id = 'uc_i12_arch_own'$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i12_archp', 'registered', 'uc-i12-mv-ua-ok')$$) || ':' ||
  pg_temp.q($$select biz_class || '/' || coalesce(archived_at::text, 'NULL') from public.people where id = 'uc_i12_archp'$$),
  '42501:42501:42501:true/uca:false|rows=1:42501:42501:42501|rows=1:rows=1:apprentice/NULL|rows=1:rows=1:apprentice/NULL',
  'It11-D2 (W11-1C): move_pipeline_card(archived, ''registered'') & 1-step promote+unarchive blocked under private/view while owner self-promo & open upline promo succeed');

-- ---------------------------------------------------------------------------
-- 18C. It11-D3 (W11-3A + It11-C2-2): can_delete_contact() subtree + sub_seeds
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, added_by) values
  ('uc_i12_k_sam',    'ucw', 'DelProv Sam',    'customer', 'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i12_k_lena',   'ucw', 'DelProv Lena',   'customer', 'ucl',         'ucl',         null),
  ('uc_i12_k_add',    'ucw', 'DelProv AddBy',  'contact',  'uc_i11_sam',  'uc_i11_sam',  'uca'),
  ('uc_i12_k_xl',     'ucw', 'DelProv XL',     'customer', 'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i12_sub_p',    'ucw', 'DelSub PrivP',   'contact',  'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i12_sub_priv', 'ucw', 'DelSub PrivC',   'contact',  'uc_i12_sub_p','uc_i12_sub_p',null),
  ('uc_i12_sub_hid',  'ucw', 'DelSub PrivG',   'contact',  'uc_i12_sub_priv','uc_i12_sub_priv',null),
  ('uc_i12_sub_sp',   'ucw', 'DelSub SaleP',   'contact',  'uc_i11_sam',  'uc_i11_sam',  null),
  ('uc_i12_sub_sc',   'ucw', 'DelSub SaleC',   'customer', 'uc_i12_sub_sp','uc_i12_sub_sp',null),
  ('uc_i12_a_own',    'ucw', 'Alex Own Del',   'contact',  'uca',         'uca',         null),
  ('uc_i12_xl_ok',    'ucw', 'XL Dep Note OK', 'contact',  'ucl',         'ucl',         null);

insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values
  ('uc_i12_sub_priv', 'ucw', 'private', 'private', 'totals_only');
insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-i12-cn-sam',  'ucw', 'uc_i12_k_sam',  'uca', 'SECRET ALEX NOTE SAM'),
  ('uc-i12-cn-lena', 'ucw', 'uc_i12_k_lena', 'uca', 'SECRET ALEX NOTE LENA'),
  ('uc-i12-cn-up',   'ucw', 'uc_i12_a_own',  'ucl', 'UPLINE NOTE ON ALEX CONTACT');
insert into public.card_tasks (id, workspace_id, entry_id, title, created_by, assignee_id) values
  ('uc-i12-ct-sam',  'ucw', 'uc_i12_k_sam',  'SECRET ALEX TASK SAM', 'uca', 'uca');
insert into public.customer_moves (id, workspace_id, entry_id, owner_id, to_column, band, moved_at, moved_by) values
  ('uc-i12-cm-xl',   'ucw', 'uc_i12_k_xl',   'ucx', 'contact', 'contact', now() - interval '2 hours', 'ucx');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i12-s-subsc', 'ucw', 'uc_i12_sub_sc', 'uca', 'Subtree Alex Sale', date '2026-08-01', 100, 50);

-- Crossline deputy Xavier leaves a non-strict card_note on Lena's open Contact
update public.people set sponsor_id = 'uc_i10_grd' where id in ('ucl', 'ucx');
insert into public.deputies (workspace_id, leader_id, deputy_id, added_by)
values ('ucw', 'uc_i10_grd', 'ucx', 'uc_i10_grd');
select pg_temp.run_as(5, $$insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values ('uc-i12-cn-xlok', 'ucw', 'uc_i12_xl_ok', 'ucx', 'Deputy note ok')$$);

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);

-- 4: It11-D3 (W11-3A + It11-C2-2 provenance & strict crossline): can_delete_contact returns false & DELETE affects 0 rows for Sam/Lena/Dee/added_by/strict-XL; notes & tasks survive intact
select is(
  (select public.can_delete_contact('uc_i11_sam', 'uc_i12_k_sam')::text || ':' ||
          public.can_delete_contact('ucl',        'uc_i12_k_lena')::text || ':' ||
          public.can_delete_contact('uc_i11_sam', 'uc_i12_k_add')::text || ':' ||
          public.can_delete_contact('uc_i11_sam', 'uc_i12_k_xl')::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  (select public.can_delete_contact('uc_i11_sam', 'uc_i12_k_sam')::text from (select pg_temp.as_login(4)) d) || '|' ||
  pg_temp.run_as(1, $$delete from public.people where id in ('uc_i12_k_sam', 'uc_i12_k_lena', 'uc_i12_k_add', 'uc_i12_k_xl')$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_i12_k_sam'$$) || '|' ||
  pg_temp.q($$select (select count(*) from public.card_notes where id in ('uc-i12-cn-sam', 'uc-i12-cn-lena'))::text || ':' ||
                     (select count(*) from public.card_tasks where id = 'uc-i12-ct-sam')::text$$),
  'false:false:false:false:false|rows=0:rows=0|2:1',
  'It11-D3 (W11-3A): can_delete_contact() blocks cascade-destruction on restricted provenance (Sam/Lena/Dee/added_by) & strict crossline moves');

-- 5: It11-D3 (It11-C2-2 Contact subtree + non-regressions): restricted subtree privacy/sales blocked; owner self-delete w/ upline note succeeds; crossline deputy non-strict note causes zero oracle/DoS; hidden target returns false
with pre_xl as (
  select (select public.can_delete_contact('ucl', 'uc_i12_xl_ok')::text from (select pg_temp.as_login(1)) l) as before_xpriv,
         pg_temp.run_as(5, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'ucx'$$) as set_xpriv
)
select is(
  (select public.can_delete_contact('uc_i11_sam', 'uc_i12_sub_p')::text || ':' ||
          public.can_delete_contact('uc_i11_sam', 'uc_i12_sub_sp')::text || ':' ||
          public.can_delete_contact('uca',        'uc_c1')::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id in ('uc_i12_sub_p', 'uc_i12_sub_sp')$$) || ':' ||
  pg_temp.q($$select owner_id from public.people where id = 'uc_i12_sub_priv'$$) || '|' ||
  (select public.can_delete_contact('uca', 'uc_i12_a_own')::text from (select pg_temp.as_login(2)) a) || ':' ||
  pg_temp.run_as(2, $$delete from public.people where id = 'uc_i12_a_own'$$) || '|' ||
  pre_xl.before_xpriv || ':' || pre_xl.set_xpriv || ':' ||
  (select public.can_delete_contact('ucl', 'uc_i12_xl_ok')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i12_xl_ok'$$),
  'false:false:false:rows=0:uc_i12_sub_p|true:rows=1|true:rows=1:true:rows=1',
  'It11-D3 (It11-C2-2): can_delete_contact() guards Contact subtree privacy/sales & hidden targets while preserving owner self-delete w/ upline note and crossline deputy no-DoS')
  from pre_xl;

select pg_temp.as_postgres();
delete from public.deputies where leader_id = 'uc_i10_grd' and deputy_id = 'ucx';
update public.people set sponsor_id = null where id in ('ucl', 'ucx');

-- ---------------------------------------------------------------------------
-- 18D. It11-D4 (It11-C2-1): 1-step & 2-step promotion + re-sponsor bypasses
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_i12_l_ownp',   'ucw', 'Lena Own PrivP', 'contact',  'ucl',           'ucl'),
  ('uc_i12_l_ownc',   'ucw', 'Lena Own PrivC', 'contact',  'uc_i12_l_ownp', 'uc_i12_l_ownp'),
  ('uc_i12_clean_p1', 'ucw', 'Clean 1Step OK', 'contact',  'uc_i11_sam',    'uc_i11_sam'),
  ('uc_i12_2s_c1p',   'ucw', '2Step PrivP',    'contact',  'uc_i11_sam',    'uc_i11_sam'),
  ('uc_i12_2s_c2p',   'ucw', '2Step PrivC',    'contact',  'uc_i12_2s_c1p', 'uc_i12_2s_c1p'),
  ('uc_i12_2s_c1s',   'ucw', '2Step SaleP',    'contact',  'uc_i11_sam',    'uc_i11_sam'),
  ('uc_i12_2s_c2s',   'ucw', '2Step SaleC',    'customer', 'uc_i12_2s_c1s', 'uc_i12_2s_c1s'),
  ('uc_i12_2s_kas',   'ucw', '2Step KAlex',    'customer', 'uc_i11_sam',    'uc_i11_sam'),
  ('uc_i12_2s_csel',  'ucw', '2Step CSeller',  'prospect', 'uc_i11_sam',    'uc_i11_sam'),
  ('uc_i12_2s_open',  'ucw', '2Step Open OK',  'contact',  'uc_i11_sam',    'uc_i11_sam');

insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values
  ('uc_i12_l_ownc', 'ucw', 'private', 'private', 'totals_only'),
  ('uc_i12_2s_c2p', 'ucw', 'private', 'private', 'totals_only');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i12-s-2sc2s', 'ucw', 'uc_i12_2s_c2s', 'uca',           '2Step C2 Pack', date '2026-08-05', 100, 50),
  ('uc-i12-s-2skas', 'ucw', 'uc_i12_2s_kas', 'uca',           '2Step KA Pack', date '2026-08-06', 100, 50),
  ('uc-i12-s-2ssel', 'ucw', 'uc_i11_abuy',   'uc_i12_2s_csel','2Step Sel Pack',date '2026-08-07', 100, 50);

-- 6: It11-D4 (It11-C2-1 1-step): direct Contact -> apprentice/ibo + sponsor_id change raises 42501 on all restricted Contacts (Lena & Dee) & Lena's own restricted subtree; clean open succeeds
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', sponsor_id = 'ucl'          where id = 'uc_i11_dp1'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', sponsor_id = 'uc_i11_open2' where id = 'uc_i11_kas'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', sponsor_id = 'ucl'          where id = 'uc_i11_map'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', sponsor_id = null           where id = 'uc_i11_csel'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'apprentice', sponsor_id = 'ucl'          where id = 'uc_i11_c1p'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'ibo',        sponsor_id = 'uc_i11_open2' where id = 'uc_i11_c1s'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', sponsor_id = 'uc_i11_open2' where id = 'uc_i12_l_ownp'$$) || '|' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice', sponsor_id = 'ucl'          where id = 'uc_i12_clean_p1'$$),
  '42501:42501:42501:42501:42501:42501:42501|rows=1',
  'It11-D4 (It11-C2-1 1-step): direct promotion + re-sponsor raises 42501 on all privacy/sale/provenance/subtree-restricted Contacts while open Contact succeeds');

-- 7: It11-D4 (It11-C2-1 2-step): promoting under Sam (direct UPDATE or move_pipeline_card('registered')) then re-sponsoring raises 42501 via can_delete_team_member() while open succeeds
select is(
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice' where id = 'uc_i12_2s_c1p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucl'       where id = 'uc_i12_2s_c1p'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice' where id = 'uc_i12_2s_c1s'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set sponsor_id = 'ucl'       where id = 'uc_i12_2s_c1s'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice' where id = 'uc_i12_2s_kas'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = null        where id = 'uc_i12_2s_kas'$$) || ':' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i12_2s_csel', 'registered', 'uc-i12-mv-2ssel')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set sponsor_id = 'ucl'       where id = 'uc_i12_2s_csel'$$) || '|' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice' where id = 'uc_i12_2s_open'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set sponsor_id = 'ucl'       where id = 'uc_i12_2s_open'$$),
  'rows=1:42501:rows=1:42501:rows=1:42501:rows=1:42501|rows=1:rows=1',
  'It11-D4 (It11-C2-1 2-step): Tier-1 sponsor reassignment enforces can_delete_team_member() (42501 on Contact subtree/sales) while open re-sponsor succeeds');

-- ---------------------------------------------------------------------------
-- 18E. It11-D5 (It11-C2-3): Invite lifecycle for prospect->contact/customer,
--      accept_invite() biz_class check, & get_invite() is_valid + catalog lock
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, archived_at, archived_by) values
  ('uc_i12_ip1',     'ucw', 'Inv Prosp->Cont', 'prospect', 'ucl', 'ucl', null,  null),
  ('uc_i12_ip2',     'ucw', 'Inv Prosp->Cust', 'prospect', 'ucl', 'ucl', null,  null),
  ('uc_i12_ip3',     'ucw', 'Inv Prosp->App',  'prospect', 'ucl', 'ucl', null,  null),
  ('uc_i12_ip_arch', 'ucw', 'Inv Arch Prosp',  'prospect', 'ucl', 'ucl', now(), 'ucl'),
  ('uc_i12_ip_ok',   'ucw', 'Inv Active Prosp','prospect', 'ucl', 'ucl', null,  null);
insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at)
values ('00000000-0000-0000-0000-000000000000', pg_temp.login(9), 'authenticated', 'authenticated', 'i12inv@demo.test', now());

-- 8: It11-D5 (It11-C2-3 trigger): prospect -> contact and prospect -> customer withdraw pending invites; prospect -> apprentice keeps pending invite
select is(
  pg_temp.run_as(1, $$insert into public.invites (id, workspace_id, token, person_id, email) values
    ('uc-i12-inv1', 'ucw', 'tok-uc-i12-1', 'uc_i12_ip1', 'i12inv@demo.test'),
    ('uc-i12-inv2', 'ucw', 'tok-uc-i12-2', 'uc_i12_ip2', 'i12inv@demo.test'),
    ('uc-i12-inv3', 'ucw', 'tok-uc-i12-3', 'uc_i12_ip3', 'i12inv@demo.test')$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'contact'    where id = 'uc_i12_ip1'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'customer'   where id = 'uc_i12_ip2'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'apprentice' where id = 'uc_i12_ip3'$$) || ':' ||
  pg_temp.q($$select (select count(*) from public.invites where person_id = 'uc_i12_ip1' and used_at is null)::text || '/' ||
                     (select count(*) from public.invites where person_id = 'uc_i12_ip2' and used_at is null)::text || '/' ||
                     (select count(*) from public.invites where person_id = 'uc_i12_ip3' and used_at is null)::text$$),
  'rows=3:rows=1:rows=1:rows=1:0/0/1',
  'It11-D5 (It11-C2-3 trigger): prospect->contact and prospect->customer withdraw pending invites while prospect->apprentice preserves them');

-- 9: It11-D5 (It11-C2-3 get_invite): anon preview returns is_valid=false for contact/customer/archived, true for active prospect/apprentice, & preserves catalog lock
select pg_temp.as_postgres();
insert into public.invites (id, workspace_id, token, person_id, sponsor_person_id, stage, name, email, created_by) values
  ('uc-i12-inv-c1',   'ucw', 'tok-uc-i12-c1',   'uc_i12_ip1',     'ucl', 'prospect', 'Inv Prosp->Cont', 'i12inv@demo.test', 'ucl'),
  ('uc-i12-inv-c2',   'ucw', 'tok-uc-i12-c2',   'uc_i12_ip2',     'ucl', 'prospect', 'Inv Prosp->Cust', 'i12inv@demo.test', 'ucl'),
  ('uc-i12-inv-arch', 'ucw', 'tok-uc-i12-arch', 'uc_i12_ip_arch', 'ucl', 'prospect', 'Inv Arch Prosp',  'i12inv@demo.test', 'ucl'),
  ('uc-i12-inv-ok',   'ucw', 'tok-uc-i12-ok',   'uc_i12_ip_ok',   'ucl', 'prospect', 'Inv Active Prosp','i12inv@demo.test', 'ucl');

select is(
  (select (select is_valid::text from public.get_invite('tok-uc-i12-c1')) || ':' ||
          (select is_valid::text from public.get_invite('tok-uc-i12-c2')) || ':' ||
          (select is_valid::text from public.get_invite('tok-uc-i12-arch')) || ':' ||
          (select is_valid::text from public.get_invite('tok-uc-i12-ok')) || ':' ||
          (select is_valid::text from public.get_invite('tok-uc-i12-3'))
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an) || '|' ||
  pg_temp.q($$select p.prosecdef::text || ':' || coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
                     has_function_privilege('public', p.oid, 'execute')::text || ':' ||
                     has_function_privilege('anon', p.oid, 'execute')::text || ':' ||
                     has_function_privilege('authenticated', p.oid, 'execute')::text
                from pg_proc p join pg_namespace n on n.oid = p.pronamespace
               where n.nspname = 'public' and p.proname = 'get_invite'$$),
  'false:false:false:true:true|true:search_path="":false:true:true',
  'It11-D5 (It11-C2-3 get_invite): anon preview returns is_valid=false for contact/customer/archived, true for active prospect/apprentice, and preserves catalog lock');

-- 10: It11-D5 (It11-C2-3 accept_invite): service-inserted invites for contact & customer fail P0002 with zero logins attached; prospect->apprentice invite still accepts cleanly
select pg_temp.as_postgres();
select is(
  pg_temp.try_as(9, $$select public.accept_invite('tok-uc-i12-c1')$$) || ':' ||
  pg_temp.try_as(9, $$select public.accept_invite('tok-uc-i12-c2')$$) || ':' ||
  pg_temp.q($$select count(*)::text from public.members where person_id in ('uc_i12_ip1', 'uc_i12_ip2') and user_id is not null$$) || '|' ||
  (select public.accept_invite('tok-uc-i12-3') from (select pg_temp.as_login(9)) u) || ':' ||
  pg_temp.q($$select count(*)::text from public.members where person_id = 'uc_i12_ip3' and user_id = pg_temp.login(9)$$),
  'P0002:P0002:0|uc_i12_ip3:1',
  'It11-D5 (It11-C2-3 accept_invite): rejects contact & customer with P0002 (0 logins attached) while accepting valid prospect->apprentice invite');

-- ===========================================================================
-- SECTION 19: Iteration 13 Hardening Regressions (It12-D1..It12-D4)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 19A. It12-D1 (W12-1A): Preserve from_biz_class & from_pipeline_stage across
--      move_pipeline_card('registered') -> undo
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed'
 where person_id in ('uca', 'ucb', 'ucx', 'uc_3h_dem', 'ucc', 'ucl');

insert into public.people (id, workspace_id, name, biz_class, pipeline_stage, sponsor_id, owner_id) values
  ('uc_i13_d1_cust',  'ucw', 'It13 Dual Cust',  'customer', null,       'uca', 'uca'),
  ('uc_i13_d1_cont',  'ucw', 'It13 Dual Cont',  'contact',  null,       'uca', 'uca'),
  ('uc_i13_d1_prosp', 'ucw', 'It13 Std Prosp',  'prospect', 'prospect', 'uca', 'uca');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_i13_d1_cust',  'ucw', 'contact'),
  ('uc_i13_d1_cont',  'ucw', 'contact'),
  ('uc_i13_d1_prosp', 'ucw', 'first_plan');

-- 1: It12-D1 (W12-1A customer under contacts=private): register -> undo preserves biz_class='customer',
--    pipeline_stage IS NULL, is_customer_upline=true, can_invite_person=false, invites INSERT=42501
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i13_d1_cust', 'registered', 'uc-i13-mv-d1cust')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i13-mv-d1cust'$$) || ':' ||
  pg_temp.q($$select biz_class || '/' || coalesce(pipeline_stage, 'NULL') from public.people where id = 'uc_i13_d1_cust'$$) || ':' ||
  (select public.is_customer_upline('uc_i13_d1_cust')::text from (select pg_temp.as_login(2)) a) || ':' ||
  (select public.can_invite_person('uc_i13_d1_cust')::text from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.try_as(1, $$insert into public.invites (id, workspace_id, token, person_id, email) values ('uc-i13-inv-cust', 'ucw', 'tok-uc-i13-cust', 'uc_i13_d1_cust', 'i13cust@demo.test')$$) || ':' ||
  pg_temp.q($$select summary from public.activity where related_person_id = 'uc_i13_d1_cust' and kind = 'stage_changed' and meta ->> 'from' = 'apprentice' order by "timestamp" desc, id desc limit 1$$),
  'rows=1:rows=1:customer/NULL:true:false:42501:Pipeline → customer',
  'It12-D1 (W12-1A customer): register -> undo preserves biz_class=customer, pipeline_stage=NULL, is_customer_upline=true, and keeps invites blocked (42501)');

-- 2: It12-D1 (W12-1A contact under contacts=view as Deputy Dee + standard prospect positive parity)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(4, $$select public.move_pipeline_card('uc_i13_d1_cont', 'registered', 'uc-i13-mv-d1cont')$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.pipeline_moves where id = 'uc-i13-mv-d1cont'$$) || ':' ||
  pg_temp.q($$select biz_class || '/' || coalesce(pipeline_stage, 'NULL') from public.people where id = 'uc_i13_d1_cont'$$) || ':' ||
  (select public.can_invite_person('uc_i13_d1_cont')::text from (select pg_temp.as_login(4)) d) || ':' ||
  pg_temp.try_as(4, $$insert into public.invites (id, workspace_id, token, person_id, email) values ('uc-i13-inv-cont', 'ucw', 'tok-uc-i13-cont', 'uc_i13_d1_cont', 'i13cont@demo.test')$$) || '|' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i13_d1_prosp', 'registered', 'uc-i13-mv-d1pr')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i13-mv-d1pr'$$) || ':' ||
  pg_temp.q($$select biz_class || '/' || coalesce(pipeline_stage, 'NULL') from public.people where id = 'uc_i13_d1_prosp'$$) || ':' ||
  (select public.can_invite_person('uc_i13_d1_prosp')::text from (select pg_temp.as_login(1)) l),
  'rows=1:rows=1:contact/NULL:false:42501|rows=1:rows=1:prospect/prospect:true',
  'It12-D1 (W12-1A contact + prospect parity): Dee register->undo preserves contact/NULL & blocks invites while standard prospect restores prospect/prospect');

-- ---------------------------------------------------------------------------
-- 19B. It12-D2 (W12-1B + It12-C2-1 Vector C): Pre-registration public.sales
--      privacy shield via sales_pre_reg_access() (zero oracle on move_pipeline_card)
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed'
 where person_id in ('uca', 'ucl');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i13_d2_k',  'ucw', 'It13 PreReg Priv', 'prospect',   'uca', 'uca', null),
  ('uc_i13_d2_v',  'ucw', 'It13 PreReg View', 'prospect',   'uca', 'uca', null),
  ('uc_i13_d2_lk', 'ucw', 'It13 Lena T1 App', 'apprentice', 'ucl', null,  (select today - 5 from uct));

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_i13_d2_k', 'ucw', 'first_plan'),
  ('uc_i13_d2_v', 'ucw', 'first_plan');

insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i13-s-lena',   'ucw', 'uc_i13_d2_k',  'ucl',        'PreReg Lena Pack', date '2026-11-01', 300, 100),
  ('uc-i13-s-sam',    'ucw', 'uc_i13_d2_k',  'uc_i11_sam', 'PreReg Sam Pack',  date '2026-11-02', 200,  80),
  ('uc-i13-s-null',   'ucw', 'uc_i13_d2_k',  null,         'PreReg Null Pack', date '2026-11-03', 150,  50),
  ('uc-i13-s-view',   'ucw', 'uc_i13_d2_v',  'ucl',        'PreReg View Pack', date '2026-11-04', 240,  90),
  ('uc-i13-s-view-a', 'ucw', 'uc_i13_d2_v',  'uca',        'PreReg Alex Pack', date '2026-11-04', 210,  70),
  ('uc-i13-s-lapp',   'ucw', 'uc_i13_d2_lk', 'uc_i11_sam', 'PreReg LeaderApp', date '2026-11-05', 180,  60);

-- Force person_id IS NULL on uc-i13-s-null (simulating seller ON DELETE SET NULL)
alter table public.sales disable trigger sales_attribute;
update public.sales set person_id = null where id = 'uc-i13-s-null';
alter table public.sales enable trigger sales_attribute;

-- 3: It12-D2 (W12-1B + Vector C private/totals_only): register succeeds (0-bit oracle), yet Lena & Dee see 0 rows
--    and UPDATE/DELETE 0 rows across Lena/Sam/NULL pre-reg sales; undo leaves all 3 sales 100% intact
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i13_d2_k', 'registered', 'uc-i13-mv-d2k')$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id in ('uc-i13-s-lena', 'uc-i13-s-sam', 'uc-i13-s-null')$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id in ('uc-i13-s-lena', 'uc-i13-s-sam', 'uc-i13-s-null')$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 0 where id in ('uc-i13-s-lena', 'uc-i13-s-sam', 'uc-i13-s-null')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id in ('uc-i13-s-lena', 'uc-i13-s-sam', 'uc-i13-s-null')$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id in ('uc-i13-s-lena', 'uc-i13-s-sam', 'uc-i13-s-null')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i13-mv-d2k'$$) || ':' ||
  pg_temp.q($$select count(*)::text || '/' || sum(pv)::numeric(10,2)::text from public.sales where id in ('uc-i13-s-lena', 'uc-i13-s-sam', 'uc-i13-s-null')$$),
  'rows=1:rows=0:rows=0:rows=0:rows=0:rows=0:rows=1:3/230.00',
  'It12-D2 (W12-1B + Vector C): pre-reg sales (Lena/Sam/NULL) stay hidden and unwritable/undeletable after register->undo under private/totals_only');

-- 4: It12-D2 (contacts=view, sales=detailed + personal Tier-1 parity): Lena & Dee read pre-reg sale (rows=1)
--    but UPDATE/DELETE return rows=0; sponsor Alex retains full SELECT/UPDATE on own pre-reg sale; post-reg personal order (person_id=customer_id) stays editable
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i13_d2_v', 'registered', 'uc-i13-mv-d2v')$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i13-s-view'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 1 where id = 'uc-i13-s-view'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i13-s-view'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id = 'uc-i13-s-view'$$) || ':' ||
  pg_temp.run_as(2, $$update public.sales set pv = 75 where id = 'uc-i13-s-view-a'$$) || '|' ||
  pg_temp.run_as(1, $$insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values ('uc-i13-s-pers', 'ucw', 'uc_i13_d2_v', 'uc_i13_d2_v', 'Personal T1', date '2026-11-06', 120, 40)$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i13-s-pers'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 45 where id = 'uc-i13-s-pers'$$),
  'rows=1:rows=1:rows=0:rows=0:rows=0:rows=1|rows=1:rows=1:rows=1',
  'It12-D2 (view + personal T1 parity): view-only blocks Lena/Dee UPDATE/DELETE on pre-reg sale while Alex retains write on own pre-reg sale & personal Tier-1 orders stay editable');

-- 5: It12-D2 (Deputy Dee vs private Leader Lena + sales_pre_reg_access fail-closed & catalog lock)
select pg_temp.as_postgres();
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('ucl', 'ucw', 'private', 'edit', 'totals_only')
on conflict (person_id) do update
  set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only';
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only' where person_id = 'uca'$$);

select is(
  (select public.sales_pre_reg_access('uc_i13_d2_lk', false)::text from (select pg_temp.as_login(4)) d) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i13-s-lapp'$$)) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id = 'uc-i13-s-lapp'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i13-s-lapp'$$)) || '|' ||
  (select coalesce(public.sales_pre_reg_access(null, false)::text, 'NULL') || ':' ||
          coalesce(public.sales_pre_reg_access('uc_i13_d2_lk', null)::text, 'NULL') || ':' ||
          coalesce(public.sales_pre_reg_access('no_such_id', false)::text, 'NULL') || ':' ||
          coalesce(public.sales_pre_reg_access('ucz1', false)::text, 'NULL') || ':' ||
          coalesce(public.sales_pre_reg_access('ucx', false)::text, 'NULL') || ':' ||
          coalesce(public.sales_pre_reg_access('uc_c1', false)::text, 'NULL')
     from (select pg_temp.as_login(1)) l) || ':' ||
  (select coalesce(public.sales_pre_reg_access('uc_i13_d2_lk', false)::text, 'NULL') from (select pg_temp.as_login(6)) c) || ':' ||
  (select coalesce(public.sales_pre_reg_access('uc_i13_d2_lk', false)::text, 'NULL')
     from (select pg_temp.as_postgres(), set_config('role', 'service_role', true), set_config('request.jwt.claims', '', true)) s) || ':' ||
  (select pg_temp.try($$select public.sales_pre_reg_access('uc_i13_d2_lk', false)$$)
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an) || '|' ||
  pg_temp.q($$select p.prosecdef::text || ':' || coalesce(array_to_string(p.proconfig, ','), '') || ':' ||
                     has_function_privilege('public', p.oid, 'execute')::text || ':' ||
                     has_function_privilege('anon', p.oid, 'execute')::text || ':' ||
                     has_function_privilege('authenticated', p.oid, 'execute')::text
                from pg_proc p join pg_namespace n on n.oid = p.pronamespace
               where n.nspname = 'public' and p.proname = 'sales_pre_reg_access'$$),
  'false:rows=0:rows=0:rows=1|false:false:false:false:false:false:false:false:42501|true:search_path="":false:false:true',
  'It12-D2: Deputy Dee blocked vs private Leader Lena; sales_pre_reg_access fails closed across NULL/bogus/cross-ws/crossline/private/candidate/service_role, refuses anon, and locks catalog');

-- ---------------------------------------------------------------------------
-- 19C. It12-D3 (W12-1C + It12-C2-1 Vector B): Block 2-level restricted
--      intermediate Contact detachment in move_pipeline_card()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
update public.upline_privacy
   set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'detailed'
 where person_id in ('uca', 'ucl');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, ditto_since, monthly_volume) values
  ('uc_i13_d3_mid',   'ucw', 'It13 Priv Mid',  'contact',  'uc_i11_sam',   'uc_i11_sam',   null,              null),
  ('uc_i13_d3_leaf',  'ucw', 'It13 Priv Leaf', 'prospect', 'uc_i13_d3_mid','uc_i13_d3_mid',date '2026-01-10', 450),
  ('uc_i13_d3_omid',  'ucw', 'It13 Open Mid',  'contact',  'uc_i11_sam',   'uc_i11_sam',   null,              null),
  ('uc_i13_d3_oleaf', 'ucw', 'It13 Open Leaf', 'prospect', 'uc_i13_d3_omid','uc_i13_d3_omid',null,            null);

insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values
  ('uc_i13_d3_mid', 'ucw', 'private', 'edit', 'totals_only');
insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_i13_d3_leaf',  'ucw', 'first_plan'),
  ('uc_i13_d3_oleaf', 'ucw', 'first_plan');
insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_i13_d3_leaf', 'ucw', 'first_sale');
insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-i13-cn-d3', 'ucw', 'uc_i13_d3_leaf', 'uc_i11_sam', 'SECRET D3 NOTE');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i13-s-d3', 'ucw', 'uc_i13_d3_leaf', 'uc_i11_sam', 'Secret D3 Pack', date '2026-11-10', 300, 120);

-- 6: It12-D3 (W12-1C + Vector B): Lena & Dee blocked (42501) across totals_only, private+detailed, & view+detailed;
--    owner_id stays uc_i13_d3_mid and hidden note/sale stay 0 rows & intact
select is(
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i13_d3_leaf', 'registered', 'uc-i13-mv-d3-1')$$) || ':' ||
  pg_temp.try_as(4, $$select public.move_pipeline_card('uc_i13_d3_leaf', 'registered', 'uc-i13-mv-d3-2')$$) || ':' ||
  (select pg_temp.q($$update public.upline_privacy set sales_access = 'detailed' where person_id = 'uc_i13_d3_mid' returning sales_access$$)) || ':' ||
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i13_d3_leaf', 'registered', 'uc-i13-mv-d3-3')$$) || ':' ||
  (select pg_temp.q($$update public.upline_privacy set contacts_access = 'view', sales_access = 'detailed' where person_id = 'uc_i13_d3_mid' returning contacts_access$$)) || ':' ||
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i13_d3_leaf', 'registered', 'uc-i13-mv-d3-4')$$) || ':' ||
  (select pg_temp.q($$update public.upline_privacy set contacts_access = 'private', sales_access = 'totals_only' where person_id = 'uc_i13_d3_mid' returning contacts_access$$)) || '|' ||
  pg_temp.q($$select biz_class || '/' || owner_id from public.people where id = 'uc_i13_d3_leaf'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-i13-cn-d3'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i13-s-d3'$$)) || ':' ||
  pg_temp.q($$select (select count(*) from public.card_notes where id = 'uc-i13-cn-d3')::text || '/' || (select count(*) from public.sales where id = 'uc-i13-s-d3')::text$$),
  '42501:42501:detailed:42501:view:42501:private|prospect/uc_i13_d3_mid:rows=0:rows=0:1/1',
  'It12-D3 (W12-1C + Vector B): 2-level detachment out from restricted intermediate Contact raises 42501 and keeps owner, notes, and sales intact');

-- 7: It12-D3 positive parity: open 2-level Contact registers cleanly onto open Tier-1 team owner
select is(
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i13_d3_oleaf', 'registered', 'uc-i13-mv-d3-ok')$$) || ':' ||
  pg_temp.q($$select biz_class || '/' || sponsor_id from public.people where id = 'uc_i13_d3_oleaf'$$),
  'rows=1:apprentice/uc_i11_sam',
  'It12-D3 positive parity: open 2-level Contact registers cleanly onto open Tier-1 team owner');

-- ---------------------------------------------------------------------------
-- 19D. It12-D4 (It12-C2-1 Vector A): Block Contact subtree privacy shield
--      severing in move_pipeline_card()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id) values
  ('uc_i13_d4_par',  'ucw', 'It13 Sub Parent', 'prospect', 'uca',           'uca'),
  ('uc_i13_d4_kid',  'ucw', 'It13 Sub Secret', 'customer', 'uc_i13_d4_par', 'uc_i13_d4_par'),
  ('uc_i13_d4_opar', 'ucw', 'It13 Open Par',   'prospect', 'uc_i11_sam',    'uc_i11_sam'),
  ('uc_i13_d4_okid', 'ucw', 'It13 Open Kid',   'customer', 'uc_i13_d4_opar','uc_i13_d4_opar');

insert into public.pipeline_cards (person_id, workspace_id, column_id) values
  ('uc_i13_d4_par',  'ucw', 'first_plan'),
  ('uc_i13_d4_opar', 'ucw', 'first_plan');
insert into public.customer_cards (entry_id, workspace_id, column_id) values
  ('uc_i13_d4_kid', 'ucw', 'first_sale');
insert into public.card_notes (id, workspace_id, entry_id, author_id, body) values
  ('uc-i13-cn-d4', 'ucw', 'uc_i13_d4_kid', 'uca', 'SECRET D4 SUBTREE NOTE');
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, amount, pv) values
  ('uc-i13-s-d4', 'ucw', 'uc_i13_d4_kid', 'uca', 'Secret D4 Pack', date '2026-11-12', 250, 100);

-- 8: It12-D4 (Vector A): promoting Contact who owns child Contacts raises 42501 for Lena & Dee across
--    contacts=private+totals_only, contacts=view+detailed, & contacts=edit+totals_only (and direct UPDATE)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i13_d4_par', 'registered', 'uc-i13-mv-d4-1')$$) || ':' ||
  pg_temp.try_as(4, $$select public.move_pipeline_card('uc_i13_d4_par', 'registered', 'uc-i13-mv-d4-2')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice' where id = 'uc_i13_d4_par'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.people where id = 'uc_i13_d4_kid'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.card_notes where id = 'uc-i13-cn-d4'$$)) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i13-s-d4'$$)) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i13_d4_par', 'registered', 'uc-i13-mv-d4-3')$$) || ':' ||
  pg_temp.try_as(4, $$select public.move_pipeline_card('uc_i13_d4_par', 'registered', 'uc-i13-mv-d4-4')$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$) || ':' ||
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i13_d4_par', 'registered', 'uc-i13-mv-d4-5')$$),
  '42501:42501:42501:rows=0:rows=0:rows=0|rows=1:42501:42501|rows=1:42501',
  'It12-D4 (Vector A): Contact subtree promotion raises 42501 for Lena & Dee across private/view/totals_only while hidden child, note, and sale stay 0 rows');

-- 9: It12-D4 positive parity: owner Alex promotes own Contact-parent under self-privacy, and open-team Lena promotes open Contact-parent
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i13_d4_par', 'registered', 'uc-i13-mv-d4-own')$$) || ':' ||
  pg_temp.q($$select biz_class || '/' || sponsor_id from public.people where id = 'uc_i13_d4_par'$$) || '|' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i13_d4_opar', 'registered', 'uc-i13-mv-d4-open')$$) || ':' ||
  pg_temp.q($$select biz_class || '/' || sponsor_id from public.people where id = 'uc_i13_d4_opar'$$),
  'rows=1:apprentice/uca|rows=1:apprentice/uc_i11_sam',
  'It12-D4 positive parity: owner Alex promotes Contact-parent under self-privacy and open upline Lena promotes open Contact-parent');

-- ===========================================================================
-- SECTION 20: Iteration 14 Hardening Regressions (It13-D1 & It13-D2)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 20A. It13-D1 (W13-1A): Re-attribute demoted team member's sales in
--      people_after_demote() so returning members' historical sales stay
--      shielded across register -> SELECT/UPDATE/DELETE -> undo
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');

-- Snapshot Lena's 2026-11 downline_monthly_sales_totals() PV for uca before logging returning member's sale
create temp table uc_i14_tot_snap as
  select coalesce((select total_pv from public.downline_monthly_sales_totals()
                    where person_id = 'uca' and month = '2026-11'), 0)::numeric as pv_before
    from (select pg_temp.as_login(1)) l;
select pg_temp.as_postgres();
grant select on uc_i14_tot_snap to public;

select pg_temp.run_as(2, $$insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date)
  values ('uc_i14_ret', 'ucw', 'Returning Member', 'apprentice', 'uca', null, (select today - 60 from uct))$$);
select pg_temp.run_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i14-s-ret', 'ucw', 'uc_i14_ret', 'Starter Kit', 400, 150, date '2026-11-15')$$);
select pg_temp.run_as(2, $$update public.people
  set biz_class = 'prospect', owner_id = 'uca', sponsor_id = 'uca', business_start_date = null
  where id = 'uc_i14_ret'$$);

-- 1: It13-D1 (W13-1A private+totals_only): people_after_demote() re-attributes person_id='uca';
--    registering returning member leaves sale hidden/unwritable/undeletable for Lena & Dee,
--    preserves exact downline_monthly_sales_totals(), survives undo, and keeps Alex's access intact
select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('uca', 'ucw', 'private', 'edit', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i14_ret', 'registered', 'uc-i14-mv-ret1')$$);

select is(
  pg_temp.q($$select person_id from public.sales where id = 'uc-i14-s-ret'$$) || ':' ||
  pg_temp.q($$select biz_class from public.people where id = 'uc_i14_ret'$$) || ':' ||
  (select ((select total_pv from public.downline_monthly_sales_totals() where person_id = 'uca' and month = '2026-11')
           - (select pv_before from uc_i14_tot_snap))::numeric(10,2)::text
     from (select pg_temp.as_login(1)) l) || '|' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i14-s-ret'$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i14-s-ret'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 0 where id = 'uc-i14-s-ret'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i14-s-ret'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id = 'uc-i14-s-ret'$$) || '|' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i14-mv-ret1'$$) || ':' ||
  pg_temp.q($$select count(*)::text || '/' || coalesce(sum(pv), 0)::numeric(10,2)::text from public.sales where id = 'uc-i14-s-ret'$$) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.sales where id = 'uc-i14-s-ret'$$)) || ':' ||
  pg_temp.run_as(2, $$update public.sales set pv = 150 where id = 'uc-i14-s-ret'$$),
  'uca:apprentice:150.00|rows=0:rows=0:rows=0:rows=0:rows=0|rows=1:1/150.00:rows=1:rows=1',
  'It13-D1 (W13-1A private+totals_only): demotion re-attributes sale to Alex, shields post-re-registration SELECT/UPDATE/DELETE, preserves totals, and survives undo');

-- 2: It13-D1 (W13-1A view+detailed & edit+totals_only): Dee & Lena cannot tamper/delete returning member's sale
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  pg_temp.run_as(4, $$select public.move_pipeline_card('uc_i14_ret', 'registered', 'uc-i14-mv-ret2')$$) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i14-s-ret'$$)) || ':' ||
  pg_temp.run_as(4, $$update public.sales set pv = 1 where id = 'uc-i14-s-ret'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id = 'uc-i14-s-ret'$$) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 1 where id = 'uc-i14-s-ret'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i14-s-ret'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.pipeline_moves where id = 'uc-i14-mv-ret2'$$) || '|' ||
  pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$) || ':' ||
  pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i14_ret', 'registered', 'uc-i14-mv-ret3')$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i14-s-ret'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 1 where id = 'uc-i14-s-ret'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i14-s-ret'$$) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i14-s-ret'$$)) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i14-mv-ret3'$$) || ':' ||
  pg_temp.q($$select count(*)::text || '/' || coalesce(sum(pv), 0)::numeric(10,2)::text from public.sales where id = 'uc-i14-s-ret'$$),
  'rows=1:rows=1:rows=0:rows=0:rows=0:rows=0:rows=1|rows=1:rows=1:rows=0:rows=0:rows=0:rows=0:rows=1:1/150.00',
  'It13-D1 (W13-1A view+detailed & edit+totals_only): returning member historical sale stays protected for Lena & Dee across all privacy modes');

-- ---------------------------------------------------------------------------
-- 20B. It13-D2 Clauses A, B, C: Harmonized public.sales_pre_reg_access()
-- ---------------------------------------------------------------------------

-- 3: It13-D2 Clause A (Secondary Reviewer Finding 1 + W13-1B Part 2a — zero privacy rows):
--    Bea records pipeline_moves + customer_moves + pipeline_step_cancellations; Lena transfers
--    prospect to crossline sibling Bo; Bo logs own sale and registers prospect -> Bo retains
--    SELECT/UPDATE/DELETE while crossline Bea's sale stays hidden
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');

select pg_temp.run_as(3, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc_i14_xl_k', 'ucw', 'Crossline Xfer Prospect', 'prospect', 'ucb', 'ucb')$$);
select pg_temp.run_as(3, $$select public.move_pipeline_card('uc_i14_xl_k', 'first_meeting', 'uc-i14-mv-xlb')$$);
select pg_temp.run_as(3, $$select public.move_customer_card('uc_i14_xl_k', 'first_meeting', 'uc-i14-cm-xlb')$$);
select pg_temp.run_as(3, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, reason_text, cancelled_by)
  values ('uc-i14-sc-xlb', 'ucw', 'recruiting', 'uc_i14_xl_k', 'ucb', 'first_meeting', 'other', 'Moved on', 'ucb')$$);
select pg_temp.run_as(3, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i14-s-xlb', 'ucw', 'uc_i14_xl_k', 'Bea PreReg Pack', 190, 60, date '2026-11-16')$$);
select pg_temp.run_as(1, $$update public.people set owner_id = 'uc_bo', sponsor_id = 'uc_bo' where id = 'uc_i14_xl_k'$$);
select pg_temp.run_as(7, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i14-s-xlbo', 'ucw', 'uc_i14_xl_k', 'Bo PreReg Pack', 450, 150, date '2026-11-17')$$);
select pg_temp.run_as(7, $$select public.move_pipeline_card('uc_i14_xl_k', 'registered', 'uc-i14-mv-xlreg')$$);

select is(
  pg_temp.q($$select biz_class from public.people where id = 'uc_i14_xl_k'$$) || ':' ||
  (select public.sales_pre_reg_access('uc_i14_xl_k', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i14_xl_k', true)::text
     from (select pg_temp.as_login(7)) b) || ':' ||
  (select pg_temp.run_as(7, $$select 1 from public.sales where id = 'uc-i14-s-xlbo'$$)) || ':' ||
  pg_temp.run_as(7, $$update public.sales set pv = 160 where id = 'uc-i14-s-xlbo'$$) || ':' ||
  (select pg_temp.run_as(7, $$select 1 from public.sales where id = 'uc-i14-s-xlb'$$)) || ':' ||
  pg_temp.run_as(7, $$delete from public.sales where id = 'uc-i14-s-xlbo'$$),
  'apprentice:true:true:rows=1:rows=1:rows=0:rows=1',
  'It13-D2 Clause A (Finding 1 + W13-1B 2a): open-team crossline transfer preserves sponsor own-sale SELECT/UPDATE/DELETE while crossline seller sale stays hidden');

-- 4: It13-D2 Clause A (zero crossline privacy oracle + upline shield):
--    After crossline Bea enables privacy, Bo's sales_pre_reg_access remains true:true (zero oracle),
--    while upline Lena and Deputy Dee are shielded (false:false) by downline Bea's historical move
select pg_temp.run_as(3, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('ucb', 'ucw', 'private', 'private', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'private', recruiting_access = 'private', sales_access = 'totals_only'$$);

select is(
  (select public.sales_pre_reg_access('uc_i14_xl_k', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i14_xl_k', true)::text
     from (select pg_temp.as_login(7)) b) || '|' ||
  (select public.sales_pre_reg_access('uc_i14_xl_k', false)::text from (select pg_temp.as_login(1)) l) || ':' ||
  (select public.sales_pre_reg_access('uc_i14_xl_k', false)::text from (select pg_temp.as_login(4)) d),
  'true:true|false:false',
  'It13-D2 Clause A: crossline former owner privacy causes zero oracle for Bo while still shielding uplines Lena & Dee');

-- 5: It13-D2 Clause B (Secondary Reviewer Finding 2):
--    Leader Lena moves & transfers prospect to Deputy Dee; Dee logs own sale & registers own recruit;
--    Lena later sets upline_privacy('private', 'edit', 'totals_only') -> Dee retains full SELECT/UPDATE/DELETE
--    on her own sale while Lena's sale & Lena's own recruit (uc_i13_d2_lk) remain blocked for Dee
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd');

select pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc_i14_dee_k', 'ucw', 'Dee Own Recruit', 'prospect', 'ucl', 'ucl')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i14_dee_k', 'first_meeting', 'uc-i14-mv-lk')$$);
select pg_temp.run_as(1, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i14-s-lk', 'ucw', 'uc_i14_dee_k', 'Leader PreReg Pack', 180, 60, date '2026-11-18')$$);
select pg_temp.run_as(1, $$update public.people set owner_id = 'ucd', sponsor_id = 'ucd' where id = 'uc_i14_dee_k'$$);
select pg_temp.run_as(4, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i14-s-dk', 'ucw', 'uc_i14_dee_k', 'Dee Own PreReg Pack', 300, 100, date '2026-11-18')$$);
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_i14_dee_k', 'registered', 'uc-i14-mv-dkreg')$$);
select pg_temp.run_as(1, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('ucl', 'ucw', 'private', 'edit', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only'$$);

select is(
  (select public.sales_pre_reg_access('uc_i14_dee_k', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i14_dee_k', true)::text
     from (select pg_temp.as_login(4)) d) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i14-s-dk'$$)) || ':' ||
  pg_temp.run_as(4, $$update public.sales set pv = 105 where id = 'uc-i14-s-dk'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id = 'uc-i14-s-dk'$$) || '|' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i14-s-lk'$$)) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id = 'uc-i14-s-lk'$$) || ':' ||
  (select public.sales_pre_reg_access('uc_i13_d2_lk', false)::text from (select pg_temp.as_login(4)) d2) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i13-s-lapp'$$)),
  'true:true:rows=1:rows=1:rows=1|rows=0:rows=0:false:rows=0',
  'It13-D2 Clause B (Finding 2): Deputy Dee keeps full access to her own sale to her own recruit when Leader enables privacy while Leader sale & Leader recruit stay blocked');

-- 6: It13-D2 Clause C (W13-1B Part 2b — 3-hop Lena -> Mid Alex (private+totals_only) -> Open Bea -> K):
--    No Tier-1 ancestor privacy bleed onto open downline Bea's pre-reg sale after registration,
--    while Mid Alex's own sale stays hidden
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd');
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('uca', 'ucw', 'private', 'edit', 'totals_only');

select pg_temp.run_as(3, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc_i14_3h_k', 'ucw', 'Open Sub Prospect', 'prospect', 'ucb', 'ucb')$$);
select pg_temp.run_as(3, $$select public.move_pipeline_card('uc_i14_3h_k', 'first_meeting', 'uc-i14-mv-3hb')$$);
select pg_temp.run_as(3, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i14-s-3hb', 'ucw', 'uc_i14_3h_k', 'Open Sub Pack', 260, 90, date '2026-11-19')$$);
select pg_temp.as_postgres();
insert into public.sales (id, workspace_id, customer_id, person_id, product, amount, pv, date)
values ('uc-i14-s-3hm', 'ucw', 'uc_i14_3h_k', 'uca', 'Mid Priv Pack', 140, 50, date '2026-11-19');
select pg_temp.run_as(3, $$select public.move_pipeline_card('uc_i14_3h_k', 'registered', 'uc-i14-mv-3hreg')$$);

select is(
  pg_temp.q($$select biz_class from public.people where id = 'uc_i14_3h_k'$$) || ':' ||
  (select public.sales_pre_reg_access('uc_i14_3h_k', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i14_3h_k', true)::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  (select public.sales_pre_reg_access('uc_i14_3h_k', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i14_3h_k', true)::text
     from (select pg_temp.as_login(4)) d) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i14-s-3hb'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 95 where id = 'uc-i14-s-3hb'$$) || '|' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i14-s-3hm'$$)) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i14-s-3hm'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 0 where id = 'uc-i14-s-3hm'$$),
  'apprentice:true:true:true:true:rows=1:rows=1|rows=0:rows=0:rows=0',
  'It13-D2 Clause C (W13-1B 2b 3-hop): private Mid does not bleed onto open Bea post-reg sale for Lena & Dee while Mid own sale stays hidden');

-- 7: It13-D2 Clause C (W13-1B Part 2b — Private Leader Lena -> Open Alex -> K as Deputy Dee):
--    Deputy Dee retains SELECT & UPDATE on open Alex's pre-reg sale after registration
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('ucl', 'ucw', 'private', 'edit', 'totals_only');

select pg_temp.run_as(2, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc_i14_pl_k', 'ucw', 'Open Downline Prospect', 'prospect', 'uca', 'uca')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i14_pl_k', 'first_meeting', 'uc-i14-mv-pla')$$);
select pg_temp.run_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i14-s-pl', 'ucw', 'uc_i14_pl_k', 'Open Alex Pack', 310, 110, date '2026-11-20')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i14_pl_k', 'registered', 'uc-i14-mv-plreg')$$);

select is(
  pg_temp.q($$select biz_class from public.people where id = 'uc_i14_pl_k'$$) || ':' ||
  (select public.sales_pre_reg_access('uc_i14_pl_k', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i14_pl_k', true)::text
     from (select pg_temp.as_login(4)) d) || ':' ||
  (select pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i14-s-pl'$$)) || ':' ||
  pg_temp.run_as(4, $$update public.sales set pv = 115 where id = 'uc-i14-s-pl'$$),
  'apprentice:true:true:rows=1:rows=1',
  'It13-D2 Clause C (W13-1B 2b Private Leader->Open Alex): Deputy Dee retains post-reg access to open downline sale');

-- 8: It13-D2 Clause C (mv_walk Contact->Tier-1 in_owner_scope boundary):
--    Private Contact under open Sam with historical move still shields Lena & Dee
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i14_pc',    'ucw', 'Priv Mid Contact', 'contact',    'uc_i11_sam', 'uc_i11_sam', null),
  ('uc_i14_c2t_k', 'ucw', 'C2T Registered',   'apprentice', 'uc_i11_sam', null,         (select today - 2 from uct));
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('uc_i14_pc', 'ucw', 'private', 'edit', 'totals_only');
insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, from_column, to_column, milestone, moved_at, moved_by)
values ('uc-i14-mv-c2t', 'ucw', 'uc_i14_c2t_k', 'uc_i14_pc', 'contact', 'first_meeting', 'first_meeting', now() - interval '2 hours', 'uc_i11_sam');

select is(
  (select public.sales_pre_reg_access('uc_i14_c2t_k', false)::text from (select pg_temp.as_login(1)) l) || ':' ||
  (select public.sales_pre_reg_access('uc_i14_c2t_k', false)::text from (select pg_temp.as_login(4)) d),
  'false:false',
  'It13-D2 Clause C (mv_walk Contact->Tier-1 boundary): private Contact historical move still shields Lena & Dee');

-- ===========================================================================
-- SECTION 21: Iteration 15 Hardening Regressions (It14-D1, It14-D2, It14-D3)
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 21A. It14-D1 (It14-C2-2): Enforce sales_pre_reg_access(s.customer_id, true)
--      in can_delete_contact(), can_delete_team_member(), &
--      can_assign_contact_owner()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, pipeline_stage, business_start_date) values
  ('uc_i15_bob', 'ucw', 'Open Bob', 'apprentice', 'ucl', null, 'apprentice', (select today - 40 from uct));

select pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id, pipeline_stage)
  values ('uc_i15_k', 'ucw', 'Shielded PreReg K', 'prospect', 'uc_i15_bob', 'uc_i15_bob', 'prospect')$$);
select pg_temp.run_as(1, $$insert into public.sales (id, workspace_id, customer_id, person_id, product, date, pv, amount)
  values ('uc-i15-s-sec', 'ucw', 'uc_i15_k', 'uc_i15_bob', 'Shielded Pack', date '2026-11-10', 250, 750)$$);
select pg_temp.run_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i15_k'$$);
select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('uca', 'ucw', 'private', 'edit', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only'$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i15_k', 'registered', 'uc-i15-mv-kreg')$$);

-- 1: It14-D1 hard-delete laundering blocked for Lena & Dee; s_secret stays hidden & intact
select is(
  (select public.sales_pre_reg_access('uc_i15_k', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i15_k', true)::text || ':' ||
          public.can_delete_team_member('uc_i15_bob')::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  (select public.can_delete_team_member('uc_i15_bob')::text
     from (select pg_temp.as_login(4)) d) || '|' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i15_bob'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.people where id = 'uc_i15_bob'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i15-s-sec'$$)) || ':' ||
  pg_temp.q($$select p.biz_class || '/' || s.person_id || '/' || s.pv::numeric(10,2)::text
                from public.people p join public.sales s on s.id = 'uc-i15-s-sec'
               where p.id = 'uc_i15_bob'$$),
  'false:false:false:false|rows=0:rows=0:rows=0:apprentice/uc_i15_bob/250.00',
  'It14-D1 (It14-C2-2): can_delete_team_member blocks hard-delete laundering of shielded pre-reg sale for Lena & Dee');

-- 2: It14-D1 demotion PV theft blocked (can_assign_contact_owner=false, UPDATE raises 42501, person_id unchanged)
select is(
  (select public.can_assign_contact_owner('uc_i15_bob', 'contact', 'ucl')::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  (select public.can_assign_contact_owner('uc_i15_bob', 'contact', 'ucl')::text
     from (select pg_temp.as_login(4)) d) || '|' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'contact'  where id = 'uc_i15_bob'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'prospect' where id = 'uc_i15_bob'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'customer' where id = 'uc_i15_bob'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'contact'  where id = 'uc_i15_bob'$$) || '|' ||
  pg_temp.q($$select person_id || '/' || pv::numeric(10,2)::text from public.sales where id = 'uc-i15-s-sec'$$),
  'false:false|42501:42501:42501:42501|uc_i15_bob/250.00',
  'It14-D1 (It14-C2-2): demotion PV theft blocked across contact/prospect/customer for Lena & Dee; sale attribution stays uc_i15_bob');

-- 3: It14-D1 can_delete_contact() parity on shielded Tier-1 pre-reg sale + open-team positive parity
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
values ('uc_i15_oc', 'ucw', 'Open Contact Seller', 'contact', 'ucl', 'ucl');
alter table public.sales disable trigger sales_attribute;
insert into public.sales (id, workspace_id, customer_id, person_id, product, date, pv, amount)
values ('uc-i15-s-oc', 'ucw', 'uc_i15_k', 'uc_i15_oc', 'Legacy Contact Pack', date '2026-11-10', 100, 300);
alter table public.sales enable trigger sales_attribute;

-- Capture shielded Contact delete check BEFORE clearing privacy
create temp table uc_i15_d1_shield as
  select (select public.can_delete_contact('ucl', 'uc_i15_oc')::text from (select pg_temp.as_login(1)) l) as can_del_oc,
         pg_temp.run_as(1, $$delete from public.people where id = 'uc_i15_oc'$$) as del_oc_res;
select pg_temp.as_postgres();
grant select on uc_i15_d1_shield to public;

-- Clear Alex privacy so team is 100% open -> evaluate STABLE guards in fresh statement
delete from public.upline_privacy where person_id = 'uca';
select is(
  (select can_del_oc || ':' || del_oc_res from uc_i15_d1_shield) || '|' ||
  (select public.can_delete_contact('ucl', 'uc_i15_oc')::text || ':' ||
          public.can_delete_team_member('uc_i15_bob')::text || ':' ||
          public.can_assign_contact_owner('uc_i15_bob', 'contact', 'ucl')::text
     from (select pg_temp.as_login(1)) l) || '|' ||
  pg_temp.run_as(1, $$delete from public.people where id = 'uc_i15_oc'$$) || ':' ||
  pg_temp.run_as(1, $$update public.people set biz_class = 'contact', owner_id = 'ucl', sponsor_id = 'ucl', business_start_date = null where id = 'uc_i15_bob'$$),
  'false:rows=0|true:true:true|rows=1:rows=1',
  'It14-D1 (It14-C2-2): can_delete_contact blocks shielded Tier-1 pre-reg sale and open-team parity restores all three guards & mutations');

-- ---------------------------------------------------------------------------
-- 21B. It14-D2 (It14-C2-1): Returning former team member re-registration undo
--      in pipeline_moves_after_delete()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, pipeline_stage, business_start_date) values
  ('uc_i15_rru_cust', 'ucw', 'Returning Cust',  'customer', 'uca', 'uca', null, null),
  ('uc_i15_rru_cont', 'ucw', 'Returning Cont',  'contact',  'uca', 'uca', null, null),
  ('uc_i15_post',     'ucw', 'PostReg Stay',    'prospect', 'ucl', 'ucl', 'prospect', null);

-- First stint registration for returning customer (backdated 7 days -> demoted back to customer)
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_rru_cust', 'first_plan', 'uc-i15-mv-rru1')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_rru_cust', 'registered', 'uc-i15-mv-rru2')$$);
select pg_temp.as_postgres();
update public.pipeline_moves set moved_at = now() - interval '7 days' where id in ('uc-i15-mv-rru1', 'uc-i15-mv-rru2');
select pg_temp.run_as(2, $$update public.people set biz_class = 'customer' where id = 'uc_i15_rru_cust'$$);

-- Second stint re-registration + unused invite + undo (IDs rru3 < rru4 for same-tx tie-break)
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_rru_cust', 'first_plan', 'uc-i15-mv-rru3')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_rru_cust', 'registered', 'uc-i15-mv-rru4')$$);
select pg_temp.run_as(2, $$insert into public.invites (id, workspace_id, token, person_id, email)
  values ('uc-i15-inv-rru1', 'ucw', 'tok-uc-i15-rru1', 'uc_i15_rru_cust', 'rru1@demo.test')$$);
select pg_temp.run_as(2, $$delete from public.pipeline_moves where id = 'uc-i15-mv-rru4'$$);

-- 4: It14-D2 returning customer re-registration undo cleanly restores customer, owner_id, bsd=NULL,
--    card_col='first_plan', withdraws unused invite (open=0, anon get_invite valid=false), & allows not_now
select is(
  pg_temp.q($$select (select count(*) from public.pipeline_moves where id = 'uc-i15-mv-rru4')::text || ':' ||
                     p.biz_class || ':' || coalesce(p.owner_id, 'NULL') || ':' ||
                     (p.business_start_date is null)::text || ':' || c.column_id || ':' ||
                     (select count(*) from public.invites where person_id = 'uc_i15_rru_cust' and used_at is null)::text
                from public.people p join public.pipeline_cards c on c.person_id = p.id
               where p.id = 'uc_i15_rru_cust'$$) || ':' ||
  (select coalesce((select is_valid from public.get_invite('tok-uc-i15-rru1')), false)::text
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an) || ':' ||
  (select (public.move_pipeline_card('uc_i15_rru_cust', 'not_now', 'uc-i15-mv-rru5') -> 'card' ->> 'column_id')
     from (select pg_temp.as_login(2)) a),
  '0:customer:uca:true:first_plan:0:false:not_now',
  'It14-D2 (It14-C2-1): returning former team member (customer) re-registration undo un-registers, withdraws invite, & permits not_now');

-- 5: It14-D2 returning contact re-registration undo cleanly restores contact, withdraws invite, & permits not_now
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_rru_cont', 'first_plan', 'uc-i15-mv-rrc1')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_rru_cont', 'registered', 'uc-i15-mv-rrc2')$$);
select pg_temp.as_postgres();
update public.pipeline_moves set moved_at = now() - interval '7 days' where id in ('uc-i15-mv-rrc1', 'uc-i15-mv-rrc2');
select pg_temp.run_as(2, $$update public.people set biz_class = 'contact' where id = 'uc_i15_rru_cont'$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_rru_cont', 'first_plan', 'uc-i15-mv-rrc3')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_rru_cont', 'registered', 'uc-i15-mv-rrc4')$$);
select pg_temp.run_as(2, $$insert into public.invites (id, workspace_id, token, person_id, email)
  values ('uc-i15-inv-rrc1', 'ucw', 'tok-uc-i15-rrc1', 'uc_i15_rru_cont', 'rrc1@demo.test')$$);
select pg_temp.run_as(2, $$delete from public.pipeline_moves where id = 'uc-i15-mv-rrc4'$$);

select is(
  pg_temp.q($$select (select count(*) from public.pipeline_moves where id = 'uc-i15-mv-rrc4')::text || ':' ||
                     p.biz_class || ':' || coalesce(p.owner_id, 'NULL') || ':' ||
                     (p.business_start_date is null)::text || ':' || c.column_id || ':' ||
                     (select count(*) from public.invites where person_id = 'uc_i15_rru_cont' and used_at is null)::text
                from public.people p join public.pipeline_cards c on c.person_id = p.id
               where p.id = 'uc_i15_rru_cont'$$) || ':' ||
  (select coalesce((select is_valid from public.get_invite('tok-uc-i15-rrc1')), false)::text
     from (select pg_temp.as_postgres(), set_config('role', 'anon', true), set_config('request.jwt.claims', '', true)) an) || ':' ||
  (select (public.move_pipeline_card('uc_i15_rru_cont', 'not_now', 'uc-i15-mv-rrc5') -> 'card' ->> 'column_id')
     from (select pg_temp.as_login(2)) a),
  '0:contact:uca:true:first_plan:0:false:not_now',
  'It14-D2 (It14-C2-1): returning former team member (contact) re-registration undo un-registers, withdraws invite, & permits not_now');

-- 6: It14-D2 post-registration return to 'registered' (post-step -> registered -> undo) does NOT un-register
select pg_temp.as_postgres();
insert into public.pipeline_steps (id, workspace_id, owner_id, band, label, position)
values ('uc-i15-poststep', 'ucw', 'ucl', 'registered', '90-Day Check', 1)
on conflict (id) do nothing;
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i15_post', 'first_plan', 'uc-i15-mv-pr1')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i15_post', 'registered', 'uc-i15-mv-pr2')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i15_post', 'uc-i15-poststep', 'uc-i15-mv-pr3')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i15_post', 'registered', 'uc-i15-mv-pr4')$$);

select is(
  pg_temp.q($$select (booking_before ? 'from_biz_class')::text from public.pipeline_moves where id = 'uc-i15-mv-pr4'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.pipeline_moves where id = 'uc-i15-mv-pr4'$$) || ':' ||
  pg_temp.q($$select p.biz_class || ':' || coalesce(p.owner_id, 'NULL') || ':' ||
                     (p.business_start_date is not null)::text || ':' || c.column_id
                from public.people p join public.pipeline_cards c on c.person_id = p.id
               where p.id = 'uc_i15_post'$$),
  'false:rows=1:apprentice:NULL:true:uc-i15-poststep',
  'It14-D2 parity: undoing post-registration move back to registered does NOT un-register apprentice');

-- ---------------------------------------------------------------------------
-- 21C. It14-D3 (W14-1A): Direct-sponsor downline-to-upline handoff own-sale
--      parity in public.sales_pre_reg_access()
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');

-- 2-person Lena -> Alex across pipeline_moves, customer_moves, & pipeline_step_cancellations
select pg_temp.run_as(2, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc_i15_h2', 'ucw', 'Handoff 2P K', 'prospect', 'uca', 'uca')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_h2', 'first_meeting', 'uc-i15-mv-h2a')$$);
select pg_temp.run_as(2, $$select public.move_customer_card('uc_i15_h2', 'first_meeting', 'uc-i15-cm-h2a')$$);
select pg_temp.run_as(2, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, reason_text, cancelled_by)
  values ('uc-i15-sc-h2a', 'ucw', 'recruiting', 'uc_i15_h2', 'uca', 'first_meeting', 'other', 'Moved', 'uca')$$);
select pg_temp.run_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i15-s-h2a', 'ucw', 'uc_i15_h2', 'Alex PreXfer Pack', 150, 50, date '2026-11-21')$$);

-- Lena takes over uc_i15_h2 while Alex is open, logs Lena's own sale, & registers uc_i15_h2
select pg_temp.run_as(1, $$update public.people set owner_id = 'ucl', sponsor_id = 'ucl' where id = 'uc_i15_h2'$$);
select pg_temp.run_as(1, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i15-s-h2l', 'ucw', 'uc_i15_h2', 'Lena Own Handoff Pack', 500, 180, date '2026-11-21')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i15_h2', 'registered', 'uc-i15-mv-h2reg')$$);

-- 7: It14-D3 (2-person Lena->Alex under sales_access=totals_only): Lena keeps true/true & own-sale SELECT/UPDATE while Alex sale stays 0
select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('uca', 'ucw', 'edit', 'edit', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only'$$);

select is(
  (select public.sales_pre_reg_access('uc_i15_h2', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i15_h2', true)::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i15-s-h2l'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 185 where id = 'uc-i15-s-h2l'$$) || '|' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i15-s-h2a'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 0 where id = 'uc-i15-s-h2a'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i15-s-h2a'$$),
  'true:true:rows=1:rows=1|rows=0:rows=0:rows=0',
  'It14-D3 (W14-1A 2-person totals_only): direct sponsor Lena keeps access to own sale after Alex handoff while Alex sale stays 0 rows');

-- 8: It14-D3 (2-person Lena->Alex under contacts=private & contacts=view): Lena keeps full SELECT/UPDATE/DELETE on own sale while Alex sale stays shielded
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
create temp table uc_i15_d3_priv as
  select (select public.sales_pre_reg_access('uc_i15_h2', false)::text || ':' ||
                 public.sales_pre_reg_access('uc_i15_h2', true)::text
            from (select pg_temp.as_login(1)) l) as fn_priv,
         (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i15-s-h2l'$$)) as own_sel_priv,
         pg_temp.run_as(1, $$update public.sales set pv = 190 where id = 'uc-i15-s-h2l'$$) as own_upd_priv,
         (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i15-s-h2a'$$)) as alex_sel_priv;
select pg_temp.as_postgres();
grant select on uc_i15_d3_priv to public;

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  (select fn_priv || ':' || own_sel_priv || ':' || own_upd_priv || ':' || alex_sel_priv from uc_i15_d3_priv) || '|' ||
  (select public.sales_pre_reg_access('uc_i15_h2', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i15_h2', true)::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i15-s-h2l'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 195 where id = 'uc-i15-s-h2l'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i15-s-h2l'$$) || ':' ||
  (select pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i15-s-h2a'$$)) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 0 where id = 'uc-i15-s-h2a'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i15-s-h2a'$$),
  'true:true:rows=1:rows=1:rows=0|true:true:rows=1:rows=1:rows=1:rows=1:rows=0:rows=0',
  'It14-D3 (W14-1A 2-person private & view): Lena keeps own-sale SELECT/UPDATE/DELETE under private & view while Alex sale stays shielded');

-- 9: It14-D3 (3-level Lena->Alex->Bea pre-reg -> post-reg cliff): Bea turns private BEFORE Alex registers;
--    direct sponsor Alex keeps own-sale SELECT/UPDATE/DELETE while Bea sale stays 0 & non-sponsor Lena stays shielded (false)
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');

select pg_temp.run_as(3, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id)
  values ('uc_i15_h3', 'ucw', 'Handoff 3L K', 'prospect', 'ucb', 'ucb')$$);
select pg_temp.run_as(3, $$select public.move_pipeline_card('uc_i15_h3', 'first_meeting', 'uc-i15-mv-h3b')$$);
select pg_temp.run_as(3, $$select public.move_customer_card('uc_i15_h3', 'first_meeting', 'uc-i15-cm-h3b')$$);
select pg_temp.run_as(3, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, reason_text, cancelled_by)
  values ('uc-i15-sc-h3b', 'ucw', 'customer', 'uc_i15_h3', 'ucb', 'first_meeting', 'other', 'Moved', 'ucb')$$);
select pg_temp.run_as(3, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i15-s-h3b', 'ucw', 'uc_i15_h3', 'Bea PreXfer Pack', 120, 40, date '2026-11-22')$$);

select pg_temp.run_as(2, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i15_h3'$$);
select pg_temp.run_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i15-s-h3a', 'ucw', 'uc_i15_h3', 'Alex Own 3L Pack', 400, 140, date '2026-11-22')$$);
select pg_temp.run_as(3, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('ucb', 'ucw', 'private', 'edit', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only'$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i15_h3', 'registered', 'uc-i15-mv-h3reg')$$);

select is(
  (select public.sales_pre_reg_access('uc_i15_h3', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i15_h3', true)::text
     from (select pg_temp.as_login(2)) a) || ':' ||
  (select pg_temp.run_as(2, $$select 1 from public.sales where id = 'uc-i15-s-h3a'$$)) || ':' ||
  pg_temp.run_as(2, $$update public.sales set pv = 145 where id = 'uc-i15-s-h3a'$$) || ':' ||
  pg_temp.run_as(2, $$delete from public.sales where id = 'uc-i15-s-h3a'$$) || '|' ||
  (select pg_temp.run_as(2, $$select 1 from public.sales where id = 'uc-i15-s-h3b'$$)) || ':' ||
  (select public.sales_pre_reg_access('uc_i15_h3', false)::text from (select pg_temp.as_login(1)) l),
  'true:true:rows=1:rows=1:rows=1|rows=0:false',
  'It14-D3 (W14-1A 3-level cliff): direct sponsor Alex keeps own-sale access after Bea privacy while Bea sale stays 0 & non-sponsor Lena stays shielded');

-- 10: It14-D3 detached private Contact parity: sp.biz_class='contact' still shields even when r.sponsor_id = me.person_id
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i15_pc',  'ucw', 'Detached Priv Contact', 'contact',    'ucl', 'ucl', null),
  ('uc_i15_dck', 'ucw', 'Direct Sponsor Target', 'apprentice', 'ucl', null,  (select today - 2 from uct));
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('uc_i15_pc', 'ucw', 'private', 'edit', 'totals_only');
insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, from_column, to_column, milestone, moved_at, moved_by)
values ('uc-i15-mv-dc', 'ucw', 'uc_i15_dck', 'uc_i15_pc', 'contact', 'first_meeting', 'first_meeting', now() - interval '2 hours', 'ucl');

select is(
  (select public.sales_pre_reg_access('uc_i15_dck', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i15_dck', true)::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  (select public.sales_pre_reg_access('uc_i15_dck', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i15_dck', true)::text
     from (select pg_temp.as_login(4)) d),
  'false:false:false:false',
  'It14-D3 parity: detached private Contact historical move still shields even when caller is direct sponsor (r.sponsor_id = me.person_id)');

-- ===========================================================================
-- SECTION 22: Iteration 16 Hardening Regressions (It15-D1 [W15-1A, W15-1B] & It15-D2 [W15-1C])
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- 22A. It15-D1 (W15-1A): 3-level Lena -> Alex -> Sam handoff across all 3 move
--      tables -> Sam returns to 'contact' under Alex -> Alex enables totals_only
--      and view+detailed -> Lena retains own-sale access & open sibling Bob stays
--      unlocked while Sam's sale (re-attributed to Alex) remains shielded
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam', 'uc_i15_pc');

select pg_temp.run_as(1, $$insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date)
  values ('uc_i16_bob', 'ucw', 'Open Sibling Bob', 'apprentice', 'ucl', null, (select today - 40 from uct))$$);
select pg_temp.run_as(2, $$insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date)
  values ('uc_i16_sam', 'ucw', 'Former Tier1 Sam', 'apprentice', 'uca', null, (select today - 60 from uct))$$);

-- Sam creates & moves 3 prospects across pipeline_moves, customer_moves, and pipeline_step_cancellations
select pg_temp.run_as(2, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_i16_a_pm', 'ucw', 'Handoff 3L PM', 'prospect', 'uc_i16_sam', 'uc_i16_sam'),
  ('uc_i16_a_cm', 'ucw', 'Handoff 3L CM', 'prospect', 'uc_i16_sam', 'uc_i16_sam'),
  ('uc_i16_a_sc', 'ucw', 'Handoff 3L SC', 'prospect', 'uc_i16_sam', 'uc_i16_sam')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i16_a_pm', 'first_meeting', 'uc-i16-mv-sam')$$);
select pg_temp.run_as(2, $$select public.move_customer_card('uc_i16_a_cm', 'first_meeting', 'uc-i16-cm-sam')$$);
select pg_temp.run_as(2, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, reason_text, cancelled_by)
  values ('uc-i16-sc-sam', 'ucw', 'recruiting', 'uc_i16_a_sc', 'uc_i16_sam', 'first_meeting', 'other', 'Moved', 'uca')$$);
select pg_temp.run_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i16-s-sam', 'ucw', 'uc_i16_a_pm', 'Sam PreDemote Pack', 180, 60, date '2026-11-23')$$);

-- Open sibling Bob logs an open pre-reg sale on uc_i16_a_pm before Lena takes over
select pg_temp.run_as(1, $$update public.people set owner_id = 'uc_i16_bob', sponsor_id = 'uc_i16_bob' where id = 'uc_i16_a_pm'$$);
select pg_temp.run_as(1, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i16-s-bob', 'ucw', 'uc_i16_a_pm', 'Bob Open PreReg Pack', 150, 50, date '2026-11-23')$$);

-- Lena takes over all 3 prospects, logs Lena's OWN sales, and registers all 3 under Lena
select pg_temp.run_as(1, $$update public.people set owner_id = 'ucl', sponsor_id = 'ucl'
  where id in ('uc_i16_a_pm', 'uc_i16_a_cm', 'uc_i16_a_sc')$$);
select pg_temp.run_as(1, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date) values
  ('uc-i16-s-lpm', 'ucw', 'uc_i16_a_pm', 'Lena Own PM Pack', 500, 180, date '2026-11-23'),
  ('uc-i16-s-lcm', 'ucw', 'uc_i16_a_cm', 'Lena Own CM Pack', 500, 180, date '2026-11-23'),
  ('uc-i16-s-lsc', 'ucw', 'uc_i16_a_sc', 'Lena Own SC Pack', 500, 180, date '2026-11-23')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i16_a_pm', 'registered', 'uc-i16-mv-reg-pm')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i16_a_cm', 'registered', 'uc-i16-mv-reg-cm')$$);
select pg_temp.run_as(1, $$select public.move_pipeline_card('uc_i16_a_sc', 'registered', 'uc-i16-mv-reg-sc')$$);

-- Sam leaves the team (returns to 'contact' under Alex; Sam's sale re-attributes to Alex) & Alex sets totals_only
select pg_temp.run_as(1, $$update public.people set biz_class = 'contact', owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i16_sam'$$);
select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('uca', 'ucw', 'edit', 'edit', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only'$$);

-- 1: It15-D1 (W15-1A totals_only): Lena keeps true/true & own-sale SELECT/UPDATE across all 3 move tables,
--    open sibling Bob stays unlocked, and Sam's re-attributed sale (person_id=uca) stays 0 rows
select is(
  (select public.sales_pre_reg_access('uc_i16_a_pm', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_a_pm', true)::text  || ':' ||
          public.sales_pre_reg_access('uc_i16_a_cm', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_a_cm', true)::text  || ':' ||
          public.sales_pre_reg_access('uc_i16_a_sc', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_a_sc', true)::text  || ':' ||
          public.can_delete_team_member('uc_i16_bob')::text       || ':' ||
          public.can_assign_contact_owner('uc_i16_bob', 'contact', 'ucl')::text
     from (select pg_temp.as_login(1)) l) || '|' ||
  pg_temp.run_as(1, $$select 1 from public.sales where id in ('uc-i16-s-lpm', 'uc-i16-s-lcm', 'uc-i16-s-lsc')$$) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 185 where id in ('uc-i16-s-lpm', 'uc-i16-s-lcm', 'uc-i16-s-lsc')$$) || '|' ||
  pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i16-s-sam'$$) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 0 where id = 'uc-i16-s-sam'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i16-s-sam'$$) || ':' ||
  pg_temp.q($$select person_id from public.sales where id = 'uc-i16-s-sam'$$),
  'true:true:true:true:true:true:true:true|rows=3:rows=3|rows=0:rows=0:rows=0:uca',
  'It15-D1 (W15-1A totals_only): returning former Tier-1 mover Sam under private Alex preserves Lena own sales & open Bob while Sam sale stays shielded');

-- 2: It15-D1 (W15-1A view+detailed): Lena retains full SELECT/UPDATE/DELETE on own sales & open Bob stays unlocked,
--    while Sam's re-attributed sale (person_id=uca) stays strictly read-only
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
select is(
  (select public.sales_pre_reg_access('uc_i16_a_pm', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_a_pm', true)::text  || ':' ||
          public.sales_pre_reg_access('uc_i16_a_cm', true)::text  || ':' ||
          public.sales_pre_reg_access('uc_i16_a_sc', true)::text  || ':' ||
          public.can_delete_team_member('uc_i16_bob')::text       || ':' ||
          public.can_assign_contact_owner('uc_i16_bob', 'contact', 'ucl')::text
     from (select pg_temp.as_login(1)) l) || '|' ||
  pg_temp.run_as(1, $$select 1 from public.sales where id in ('uc-i16-s-lpm', 'uc-i16-s-lcm', 'uc-i16-s-lsc')$$) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 190 where id in ('uc-i16-s-lpm', 'uc-i16-s-lcm', 'uc-i16-s-lsc')$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id in ('uc-i16-s-lpm', 'uc-i16-s-lcm', 'uc-i16-s-lsc')$$) || '|' ||
  pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i16-s-sam'$$) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 0 where id = 'uc-i16-s-sam'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i16-s-sam'$$),
  'true:true:true:true:true:true|rows=3:rows=3:rows=3|rows=1:rows=0:rows=0',
  'It15-D1 (W15-1A view+detailed): Lena retains full own-sale CRUD & open Bob stays unlocked while Sam sale stays read-only');

-- ---------------------------------------------------------------------------
-- 22B. It15-D1 (W15-1B): Active Deputy Dee on open Leader Lena's downline-to-
--      upline handoff keeps true/true & SELECT/UPDATE/DELETE under Alex's
--      totals_only / private / view, Alex's sale stays shielded, AND private
--      Leader Lena independently shields Lena from Dee
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');

select pg_temp.run_as(2, $$insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('uc_i16_b_pm', 'ucw', 'Deputy Handoff PM', 'prospect', 'uca', 'uca'),
  ('uc_i16_b_cm', 'ucw', 'Deputy Handoff CM', 'prospect', 'uca', 'uca'),
  ('uc_i16_b_sc', 'ucw', 'Deputy Handoff SC', 'prospect', 'uca', 'uca')$$);
select pg_temp.run_as(2, $$select public.move_pipeline_card('uc_i16_b_pm', 'first_meeting', 'uc-i16-mv-ba')$$);
select pg_temp.run_as(2, $$select public.move_customer_card('uc_i16_b_cm', 'first_meeting', 'uc-i16-cm-ba')$$);
select pg_temp.run_as(2, $$insert into public.pipeline_step_cancellations
  (id, workspace_id, board, card_id, owner_id, column_id, reason, reason_text, cancelled_by)
  values ('uc-i16-sc-ba', 'ucw', 'recruiting', 'uc_i16_b_sc', 'uca', 'first_meeting', 'other', 'Moved', 'uca')$$);
select pg_temp.run_as(2, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date)
  values ('uc-i16-s-ba', 'ucw', 'uc_i16_b_pm', 'Alex PreHandoff Pack', 200, 70, date '2026-11-23')$$);

-- Active Deputy Dee takes over all 3 for OPEN Leader Lena, logs Lena's sales, and registers all 3
select pg_temp.run_as(4, $$update public.people set owner_id = 'ucl', sponsor_id = 'ucl'
  where id in ('uc_i16_b_pm', 'uc_i16_b_cm', 'uc_i16_b_sc')$$);
select pg_temp.run_as(4, $$insert into public.sales (id, workspace_id, customer_id, product, amount, pv, date) values
  ('uc-i16-s-dlpm', 'ucw', 'uc_i16_b_pm', 'Lena Sale By Dee PM', 500, 180, date '2026-11-23'),
  ('uc-i16-s-dlcm', 'ucw', 'uc_i16_b_cm', 'Lena Sale By Dee CM', 500, 180, date '2026-11-23'),
  ('uc-i16-s-dlsc', 'ucw', 'uc_i16_b_sc', 'Lena Sale By Dee SC', 500, 180, date '2026-11-23')$$);
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_i16_b_pm', 'registered', 'uc-i16-mv-breg-pm')$$);
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_i16_b_cm', 'registered', 'uc-i16-mv-breg-cm')$$);
select pg_temp.run_as(4, $$select public.move_pipeline_card('uc_i16_b_sc', 'registered', 'uc-i16-mv-breg-sc')$$);

-- 3: It15-D1 (W15-1B Alex totals_only & private): Deputy Dee retains access to open Leader Lena's sales
--    across all 3 move tables while Alex's sale stays 0 rows
select pg_temp.run_as(2, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('uca', 'ucw', 'edit', 'edit', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'edit', recruiting_access = 'edit', sales_access = 'totals_only'$$);

create temp table uc_i16_b_tot as
  select (select public.sales_pre_reg_access('uc_i16_b_pm', false)::text || ':' ||
                 public.sales_pre_reg_access('uc_i16_b_pm', true)::text  || ':' ||
                 public.sales_pre_reg_access('uc_i16_b_cm', true)::text  || ':' ||
                 public.sales_pre_reg_access('uc_i16_b_sc', true)::text
            from (select pg_temp.as_login(4)) d) as fn_tot,
         pg_temp.run_as(4, $$select 1 from public.sales where id in ('uc-i16-s-dlpm', 'uc-i16-s-dlcm', 'uc-i16-s-dlsc')$$) as sel_tot,
         pg_temp.run_as(4, $$update public.sales set pv = 185 where id in ('uc-i16-s-dlpm', 'uc-i16-s-dlcm', 'uc-i16-s-dlsc')$$) as upd_tot,
         pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i16-s-ba'$$) as alex_sel_tot;
select pg_temp.as_postgres();
grant select on uc_i16_b_tot to public;

select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only' where person_id = 'uca'$$);
select is(
  (select fn_tot || ':' || sel_tot || ':' || upd_tot || ':' || alex_sel_tot from uc_i16_b_tot) || '|' ||
  (select public.sales_pre_reg_access('uc_i16_b_pm', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_b_pm', true)::text
     from (select pg_temp.as_login(4)) d) || ':' ||
  pg_temp.run_as(4, $$select 1 from public.sales where id in ('uc-i16-s-dlpm', 'uc-i16-s-dlcm', 'uc-i16-s-dlsc')$$) || ':' ||
  pg_temp.run_as(4, $$update public.sales set pv = 190 where id in ('uc-i16-s-dlpm', 'uc-i16-s-dlcm', 'uc-i16-s-dlsc')$$) || ':' ||
  pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i16-s-ba'$$),
  'true:true:true:true:rows=3:rows=3:rows=0|true:true:rows=3:rows=3:rows=0',
  'It15-D1 (W15-1B totals_only & private): active Deputy Dee keeps open Leader Lena handoff access while Alex sale stays 0 rows');

-- 4: It15-D1 (W15-1B view+detailed + private Leader Lena shield): Dee keeps CRUD under Alex view while Alex sale stays
--    read-only, AND when Lena turns private, Dee is cleanly blocked (false/false, SELECT/UPDATE/DELETE 0)
select pg_temp.run_as(2, $$update public.upline_privacy set contacts_access = 'view', recruiting_access = 'edit', sales_access = 'detailed' where person_id = 'uca'$$);
create temp table uc_i16_b_view as
  select (select public.sales_pre_reg_access('uc_i16_b_pm', false)::text || ':' ||
                 public.sales_pre_reg_access('uc_i16_b_pm', true)::text
            from (select pg_temp.as_login(4)) d) as fn_view,
         pg_temp.run_as(4, $$delete from public.sales where id in ('uc-i16-s-dlcm', 'uc-i16-s-dlsc')$$) as del_view,
         pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i16-s-ba'$$) as alex_sel_view,
         pg_temp.run_as(4, $$update public.sales set pv = 0 where id = 'uc-i16-s-ba'$$) as alex_upd_view,
         pg_temp.run_as(4, $$delete from public.sales where id = 'uc-i16-s-ba'$$) as alex_del_view;
select pg_temp.as_postgres();
grant select on uc_i16_b_view to public;

select pg_temp.run_as(1, $$insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
  values ('ucl', 'ucw', 'private', 'edit', 'totals_only')
  on conflict (person_id) do update
    set contacts_access = 'private', recruiting_access = 'edit', sales_access = 'totals_only'$$);

select is(
  (select fn_view || ':' || del_view || ':' || alex_sel_view || ':' || alex_upd_view || ':' || alex_del_view from uc_i16_b_view) || '|' ||
  (select public.sales_pre_reg_access('uc_i16_b_pm', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_b_pm', true)::text
     from (select pg_temp.as_login(4)) d) || ':' ||
  pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i16-s-dlpm'$$) || ':' ||
  pg_temp.run_as(4, $$update public.sales set pv = 0 where id = 'uc-i16-s-dlpm'$$) || ':' ||
  pg_temp.run_as(4, $$delete from public.sales where id = 'uc-i16-s-dlpm'$$),
  'true:true:rows=2:rows=1:rows=0:rows=0|false:false:rows=0:rows=0:rows=0',
  'It15-D1 (W15-1B view + private Leader): Dee keeps CRUD under Alex view while Alex stays read-only, and private Lena shields Lena from Dee');

-- ---------------------------------------------------------------------------
-- 22C. It15-D2 (W15-1C): Detached private Contact ('contact'/'prospect'/'customer')
--      holding historical owner_id provenance across pipeline_moves, customer_moves,
--      and pipeline_step_cancellations cannot be promoted (move_pipeline_card OR
--      direct UPDATE), deleted, or reassigned by Lena or Dee (plus 2-hop subtree)
-- ---------------------------------------------------------------------------
select pg_temp.as_postgres();
delete from public.upline_privacy where person_id in ('ucl', 'uca', 'ucb', 'uc_bo', 'ucd', 'uc_i11_sam');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i16_pc_c', 'ucw', 'Priv Contact PM',  'contact',    'ucl', 'ucl', null),
  ('uc_i16_pc_p', 'ucw', 'Priv Prospect CM', 'prospect',   'ucl', 'ucl', null),
  ('uc_i16_pc_u', 'ucw', 'Priv Customer SC', 'customer',   'ucl', 'ucl', null),
  ('uc_i16_k_pm', 'ucw', 'Shield Target PM', 'apprentice', 'ucl', null,  (select today - 2 from uct)),
  ('uc_i16_k_cm', 'ucw', 'Shield Target CM', 'apprentice', 'ucl', null,  (select today - 2 from uct)),
  ('uc_i16_k_sc', 'ucw', 'Shield Target SC', 'apprentice', 'ucl', null,  (select today - 2 from uct));

insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access) values
  ('uc_i16_pc_c', 'ucw', 'private', 'edit', 'totals_only'),
  ('uc_i16_pc_p', 'ucw', 'edit',    'edit', 'totals_only'),
  ('uc_i16_pc_u', 'ucw', 'view',    'edit', 'detailed');

insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, from_column, to_column, milestone, moved_at, moved_by)
values ('uc-i16-mv-pc', 'ucw', 'uc_i16_k_pm', 'uc_i16_pc_c', 'contact', 'first_meeting', 'first_meeting', now() - interval '2 hours', 'ucl');
insert into public.customer_moves (id, workspace_id, entry_id, owner_id, from_column, to_column, band, moved_at, moved_by)
values ('uc-i16-cm-pc', 'ucw', 'uc_i16_k_cm', 'uc_i16_pc_p', 'contact', 'first_meeting', 'first_meeting', now() - interval '2 hours', 'ucl');
insert into public.pipeline_step_cancellations (id, workspace_id, board, card_id, owner_id, column_id, reason, reason_text, cancelled_by)
values ('uc-i16-sc-pc', 'ucw', 'customer', 'uc_i16_k_sc', 'uc_i16_pc_u', 'first_meeting', 'other', 'Moved', 'ucl');

insert into public.sales (id, workspace_id, customer_id, person_id, product, amount, pv, date) values
  ('uc-i16-s-sec-pm', 'ucw', 'uc_i16_k_pm', 'ucl', 'Shielded Sale PM', 600, 200, date '2026-11-23'),
  ('uc-i16-s-sec-cm', 'ucw', 'uc_i16_k_cm', 'ucl', 'Shielded Sale CM', 600, 200, date '2026-11-23'),
  ('uc-i16-s-sec-sc', 'ucw', 'uc_i16_k_sc', 'ucl', 'Shielded Sale SC', 600, 200, date '2026-11-23');

-- 5: It15-D2 (W15-1C move_pipeline_card): blocked with 42501 across contact/prospect/customer & all 3 move tables for Lena & Dee
select is(
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i16_pc_c', 'registered', 'uc-i16-byp-1')$$) || ':' ||
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i16_pc_p', 'registered', 'uc-i16-byp-2')$$) || ':' ||
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i16_pc_u', 'registered', 'uc-i16-byp-3')$$) || '|' ||
  pg_temp.try_as(4, $$select public.move_pipeline_card('uc_i16_pc_c', 'registered', 'uc-i16-byp-4')$$) || ':' ||
  pg_temp.try_as(4, $$select public.move_pipeline_card('uc_i16_pc_p', 'registered', 'uc-i16-byp-5')$$) || ':' ||
  pg_temp.try_as(4, $$select public.move_pipeline_card('uc_i16_pc_u', 'registered', 'uc-i16-byp-6')$$) || '|' ||
  pg_temp.q($$select string_agg(biz_class, ':' order by id) from public.people where id in ('uc_i16_pc_c', 'uc_i16_pc_p', 'uc_i16_pc_u')$$),
  '42501:42501:42501|42501:42501:42501|contact:prospect:customer',
  'It15-D2 (W15-1C move_pipeline_card): blocks upline promotion of detached private contact/prospect/customer across all 3 move tables for Lena & Dee');

-- 6: It15-D2 (W15-1C direct UPDATE people): blocked with 42501 across apprentice & ibo for Lena & Dee
select is(
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, business_start_date = (select today from uct) where id = 'uc_i16_pc_c'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'ibo',        owner_id = null, business_start_date = (select today from uct) where id = 'uc_i16_pc_p'$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, business_start_date = (select today from uct) where id = 'uc_i16_pc_u'$$) || '|' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'apprentice', owner_id = null, business_start_date = (select today from uct) where id = 'uc_i16_pc_c'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'apprentice', owner_id = null, business_start_date = (select today from uct) where id = 'uc_i16_pc_p'$$) || ':' ||
  pg_temp.try_as(4, $$update public.people set biz_class = 'apprentice', owner_id = null, business_start_date = (select today from uct) where id = 'uc_i16_pc_u'$$),
  '42501:42501:42501|42501:42501:42501',
  'It15-D2 (W15-1C direct UPDATE): people_guard blocks direct promotion of detached private contacts to apprentice/ibo for Lena & Dee');

-- 7: It15-D2 adjacent mutations (DELETE, reassign, archive) cannot shatter shield; sales_pre_reg_access & sales RLS stay intact
create temp table uc_i16_c_mut as
  select (select public.can_delete_contact('ucl', 'uc_i16_pc_c')::text from (select pg_temp.as_login(1)) l) as can_del,
         pg_temp.run_as(1, $$delete from public.people where id = 'uc_i16_pc_c'$$) as del_l,
         pg_temp.run_as(4, $$delete from public.people where id = 'uc_i16_pc_c'$$) as del_d,
         pg_temp.try_as(1, $$update public.people set owner_id = 'uca', sponsor_id = 'uca' where id = 'uc_i16_pc_c'$$) as reasgn_l,
         pg_temp.run_as(1, $$update public.people set archived_at = now() where id = 'uc_i16_pc_c'$$) as arch_l;
select pg_temp.as_postgres();
grant select on uc_i16_c_mut to public;

select is(
  (select can_del || ':' || del_l || ':' || del_d || ':' || reasgn_l || ':' || arch_l from uc_i16_c_mut) || ':' ||
  pg_temp.q($$select (archived_at is not null)::text from public.people where id = 'uc_i16_pc_c'$$) || '|' ||
  (select public.sales_pre_reg_access('uc_i16_k_pm', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_k_pm', true)::text  || ':' ||
          public.sales_pre_reg_access('uc_i16_k_cm', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_k_sc', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_k_sc', true)::text
     from (select pg_temp.as_login(1)) l) || '|' ||
  pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i16-s-sec-pm'$$) || ':' ||
  pg_temp.run_as(4, $$select 1 from public.sales where id = 'uc-i16-s-sec-pm'$$) || ':' ||
  pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i16-s-sec-cm'$$) || ':' ||
  pg_temp.run_as(1, $$update public.sales set pv = 999 where id = 'uc-i16-s-sec-sc'$$) || ':' ||
  pg_temp.run_as(1, $$delete from public.sales where id = 'uc-i16-s-sec-sc'$$),
  'false:rows=0:rows=0:42501:rows=1:true|false:false:false:true:false|rows=0:rows=0:rows=0:rows=0:rows=0',
  'It15-D2 (W15-1C defense-in-depth): DELETE/reassign blocked, archive preserves shield, and sales_pre_reg_access & sales RLS stay intact');

-- 8: It15-D2 2-hop detached private Contact subtree (uc_i16_pc2 [private+detailed] -> uc_i16_ch2 [prospect owning move on uc_i16_k2])
select pg_temp.as_postgres();
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('uc_i16_pc2', 'ucw', 'Priv Parent Contact',  'contact',    'ucl',        'ucl',        null),
  ('uc_i16_ch2', 'ucw', 'Child Provenance Pro', 'prospect',   'uc_i16_pc2', 'uc_i16_pc2', null),
  ('uc_i16_k2',  'ucw', 'Subtree Shield K2',    'apprentice', 'ucl',        null,         (select today - 2 from uct));
insert into public.upline_privacy (person_id, workspace_id, contacts_access, recruiting_access, sales_access)
values ('uc_i16_pc2', 'ucw', 'private', 'edit', 'detailed');
insert into public.pipeline_moves (id, workspace_id, person_id, owner_id, from_column, to_column, milestone, moved_at, moved_by)
values ('uc-i16-mv-ch2', 'ucw', 'uc_i16_k2', 'uc_i16_ch2', 'contact', 'first_meeting', 'first_meeting', now() - interval '2 hours', 'ucl');
insert into public.sales (id, workspace_id, customer_id, person_id, product, amount, pv, date)
values ('uc-i16-s-sec2', 'ucw', 'uc_i16_k2', 'ucl', 'Subtree Shielded Sale', 600, 200, date '2026-11-23');

select is(
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i16_pc2', 'registered', 'uc-i16-byp-p2')$$) || ':' ||
  pg_temp.try_as(1, $$select public.move_pipeline_card('uc_i16_ch2', 'registered', 'uc-i16-byp-c2')$$) || ':' ||
  pg_temp.try_as(1, $$update public.people set biz_class = 'apprentice', owner_id = null, business_start_date = (select today from uct) where id = 'uc_i16_pc2'$$) || '|' ||
  (select public.sales_pre_reg_access('uc_i16_k2', false)::text || ':' ||
          public.sales_pre_reg_access('uc_i16_k2', true)::text
     from (select pg_temp.as_login(1)) l) || ':' ||
  pg_temp.run_as(1, $$select 1 from public.sales where id = 'uc-i16-s-sec2'$$),
  '42501:42501:42501|false:false:rows=0',
  'It15-D2 (W15-1C 2-hop subtree): blocks promoting private Contact parent or provenance-holding child Contact, keeping shield & SELECT 0 intact');

select * from finish();
rollback;

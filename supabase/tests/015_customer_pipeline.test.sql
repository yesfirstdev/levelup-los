-- Your list and the customer pipeline (migration 20261014000500_customer_pipeline):
-- who reads and writes lists, cards and moves (the recruiting pipeline's
-- rules), move_customer_card() making a customer at First sale and marking
-- On Ditto, undo, inherited steps and their locks.
--
-- Seed facts (src/data/customerPipeline/seed.ts): Maria (1) owns the steps
-- cs-sampled (Contact band), cs-pm2 (First meeting) and cs-sbox (First
-- sale). Lists: le-1-* Maria, le-2-* Anita, le-3-* David, le-4-* Jamal,
-- le-6-* Marcus, le-700-* Tasha (apprentice under Jamal). le-700-1 Dana Lewis
-- and le-700-2 Chris Mora are not contacted yet (no card); le-700-20 Lena
-- Duarte is at First sale, linked to Tasha's customer c11; le-1-24 Jay
-- Holloway sits in cs-pm2; le-3-1 Carmen Diaz is David's (a crossline to
-- Anita and Jamal). Jamal (4) is under Anita (2) under Maria (1); Beau (20) is
-- a candidate.
begin;
create extension if not exists pgtap with schema extensions;
select plan(60);

create function pg_temp.login(p_person text) returns void language plpgsql as $$
declare
  v_uid uuid := ('00000000-0000-4000-8000-' || lpad(p_person, 12, '0'))::uuid;
begin
  perform set_config('role', 'postgres', true);
  insert into auth.users (instance_id, id, aud, role, email)
  values ('00000000-0000-0000-0000-000000000000', v_uid, 'authenticated', 'authenticated',
          'person' || p_person || '@demo.test')
  on conflict (id) do nothing;
  update public.members set user_id = v_uid where person_id = p_person and user_id is null;
  perform set_config('role', 'authenticated', true);
  perform set_config('request.jwt.claims', json_build_object(
    'sub', '00000000-0000-4000-8000-' || lpad(p_person, 12, '0'), 'role', 'authenticated')::text, true);
end $$;
create function pg_temp.logout() returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', '', true);
end $$;
-- Rows a statement changed, as the current user (row-level security applies).
create function pg_temp.affected(p_sql text) returns integer language plpgsql as $$
declare
  n integer;
begin
  execute p_sql;
  get diagnostics n = row_count;
  return n;
end $$;
create function pg_temp.card_column(p_entry text) returns text language sql as $$
  select column_id from public.customer_cards where entry_id = p_entry
$$;

-- Schema and seed ---------------------------------------------------------------
select has_table('public', 'upline_privacy', 'upline_privacy exists');
select has_table('public', 'customer_steps', 'customer_steps exists');
select has_table('public', 'customer_step_hides', 'customer_step_hides exists');
select has_table('public', 'customer_cards', 'customer_cards exists');
select has_table('public', 'customer_moves', 'customer_moves exists');
select has_column('public', 'people', 'ditto_since', 'people.ditto_since exists');
select is((select name from public.people where id = 'le-700-1'), 'Dana Lewis', 'seed: Tasha''s first contact');
select is((select row(biz_class, owner_id, name)::text from public.people where id = 'c11'),
  row('customer', '700', 'Lena Duarte')::text,
  'seed: Lena Duarte is Tasha''s customer');

-- Visibility: Jamal sees his contacts and Tasha's by default, never his upline's or a crossline's ---
select pg_temp.login('4');
select is(array(select distinct owner_id from public.people where id like 'le-%' order by 1),
  array['4', '700'], 'Jamal reads his own contacts and his downline''s');
select is((select count(*)::int from public.customer_steps), 3,
  'Jamal inherits Maria''s three customer steps');
select is(pg_temp.card_column('c11'), 'first_sale', 'Jamal sees Tasha''s customer cards');
select is(pg_temp.card_column('le-1-24'), null, 'not his upline''s cards');
select is((select count(*)::int from public.customer_moves where owner_id not in ('4', '700')), 0,
  'only moves of his team''s contacts');
select is((select count(*)::int from public.people where id = 'c11'), 1,
  'Jamal sees Tasha''s customer by default');

-- Contacts: the owner and uplines write; upline_privacy can restrict to view or private ---
select lives_ok($$insert into public.people (id, biz_class, owner_id, sponsor_id, name, how_known)
  values ('le-test-1', 'contact', '700', '700', 'Test Friend', 'Gym')$$, 'Jamal adds a contact for Tasha');
select is((select added_by from public.people where id = 'le-test-1'), '4',
  'the contact shows who added it');
select throws_ok($$insert into public.people (biz_class, owner_id, sponsor_id, name) values ('contact', '3', '3', 'Sneaky')$$,
  '42501', null, 'not to a crossline''s list');
select throws_ok($$insert into public.people (biz_class, owner_id, sponsor_id, name) values ('contact', '1', '1', 'Sneaky')$$,
  '42501', null, 'not to his upline''s list');
select throws_ok($$insert into public.people (biz_class, owner_id, sponsor_id, name) values ('contact', '9', '9', 'Sneaky')$$,
  '23514', null, 'prospects cannot own contacts');
select throws_ok($$insert into public.people (biz_class, owner_id, sponsor_id, name) values ('contact', '4', '4', '  ')$$,
  '23514', null, 'a name is needed');
select is(pg_temp.affected($$update public.people set rating = 'hot' where id = 'le-700-1'$$), 1,
  'Jamal edits a contact of Tasha''s');
select throws_ok($$update public.people set owner_id = '3' where id = 'le-700-1'$$,
  '42501', null, 'a contact never moves to a crossline');

select pg_temp.login('700');
insert into public.upline_privacy (workspace_id, person_id, contacts_access) values ('w1', '700', 'view');
select pg_temp.login('4');
select is((select count(*)::int from public.people where id = 'c11'), 1,
  'with contacts_access=view Jamal still sees Tasha''s customer');
select throws_ok($$insert into public.people (id, biz_class, owner_id, sponsor_id, name) values ('le-test-2', 'contact', '700', '700', 'Blocked')$$,
  '42501', null, 'with contacts_access=view Jamal cannot add contacts for Tasha');
select throws_ok($$select public.move_customer_card('le-700-1', 'contact')$$,
  '42501', null, 'nor move Tasha''s customer card');
select pg_temp.login('700');
update public.upline_privacy set contacts_access = 'private' where person_id = '700';
select pg_temp.login('4');
select is((select count(*)::int from public.people where id = 'c11'), 0,
  'with contacts_access=private Jamal does not see Tasha''s customer');
select is((select count(*)::int from public.customer_cards where entry_id = 'c11'), 0,
  'nor Tasha''s customer card');
select pg_temp.logout();
delete from public.upline_privacy where person_id = '700';
select pg_temp.login('4');

-- Cards and moves only through move_customer_card() ---------------------------------
select throws_ok($$insert into public.customer_moves (entry_id, owner_id, to_column, band)
  values ('le-700-1', '700', 'on_ditto', 'on_ditto')$$, '42501', null, 'nobody writes a move directly');
select throws_ok($$insert into public.customer_cards (entry_id, column_id) values ('le-700-1', 'contact')$$,
  '42501', null, 'a new card starts in Not contacted yet');
select throws_ok($$update public.customer_cards set column_id = 'on_ditto' where entry_id = 'c11'$$,
  '42501', null, 'a card''s column changes only through a move');
select lives_ok($$update public.customer_cards set note = 'Offer Ditto' where entry_id = 'c11'$$,
  'the note is edited directly');
select throws_ok($$select public.move_customer_card('le-700-1', 'not_contacted')$$, '22023', null,
  'already there (a contact without a card is in Not contacted yet)');
select throws_ok($$select public.move_customer_card('le-700-1', 'cs-nowhere')$$, '22023', null,
  'unknown columns are refused');
select throws_ok($$select public.move_customer_card('le-3-1', 'contact')$$, 'P0002', null,
  'a crossline''s contacts can''t be moved');

select lives_ok($$select public.move_customer_card('le-700-1', 'cs-sampled', 'cm-test-1')$$,
  'Jamal moves Tasha''s contact to an inherited step');
select is(pg_temp.card_column('le-700-1'), 'cs-sampled', 'the card is in the step');
select is((select row(from_column, band, owner_id, moved_by)::text from public.customer_moves where id = 'cm-test-1'),
  row(null::text, 'contact', '700', '4')::text, 'the move is recorded under Tasha, by Jamal');

-- First sale & On Ditto update the unified Contact in place -------------------------
select lives_ok($$select public.move_customer_card('le-700-2', 'first_sale', 'cm-test-2')$$,
  'straight to First sale');
select is(pg_temp.card_column('le-700-2'), 'first_sale', 'Chris Mora card is in First sale');
select is((select created_customer_id from public.customer_moves where id = 'cm-test-2'), null,
  'no duplicate customer row is created');
select pg_temp.logout();
select is((select row(biz_class, owner_id, name)::text from public.people where id = 'le-700-2'),
  row('contact', '700', 'Chris Mora')::text, 'Chris Mora remains the unified Contact row under Tasha');

select pg_temp.login('4');
select lives_ok($$select public.move_customer_card('le-700-2', 'on_ditto', 'cm-test-3')$$, 'then On Ditto');
select pg_temp.logout();
select ok((select ditto_since is not null from public.people where id = 'le-700-2'), 'marked on Ditto');
select ok((select set_ditto from public.customer_moves where id = 'cm-test-3'), 'the move remembers it');

-- Undo: only your own latest move, within the hour ---------------------------------------
select pg_temp.login('2');
select is(pg_temp.affected($$delete from public.customer_moves where id = 'cm-test-3'$$), 0,
  'Anita can''t undo Jamal''s move');
select pg_temp.login('4');
select is(pg_temp.affected($$delete from public.customer_moves where id = 'cm-test-2'$$), 0,
  'only the latest move of a contact can be undone');
select is(pg_temp.affected($$delete from public.customer_moves where id = 'cm-test-3'$$), 1,
  'Jamal undoes his On Ditto move');
select is(pg_temp.card_column('le-700-2'), 'first_sale', 'the card goes back');
select pg_temp.logout();
select is((select ditto_since from public.people where id = 'le-700-2'), null, 'and Ditto is cleared');
select pg_temp.login('4');
select is(pg_temp.affected($$delete from public.customer_moves where id = 'cm-test-2'$$), 1,
  'then the first sale');
select is(pg_temp.card_column('le-700-2'), null, 'the contact is back in Not contacted yet (no card)');
select pg_temp.logout();
select is((select row(biz_class, owner_id)::text from public.people where id = 'le-700-2'),
  row('contact', '700')::text, 'the unified Contact stays');

-- Steps: inherited and hidden like recruiting steps; milestones are locked -----------------
select pg_temp.login('4');
select lives_ok($$insert into public.customer_step_hides (step_id) values ('cs-sampled')$$,
  'Jamal hides an upline''s step for his team');
select throws_ok($$insert into public.customer_steps (band, label) values ('first_sale', 'On Ditto')$$,
  '23514', null, 'a step can''t take a milestone''s name');
select throws_ok($$insert into public.customer_steps (band, label) values ('on_ditto', 'After')$$,
  '23514', null, 'nothing comes after On Ditto');
select is(pg_temp.affected($$update public.customer_steps set label = 'Renamed' where id = 'cs-pm2'$$), 0,
  'nobody renames an upline''s step');
select pg_temp.login('1');
select lives_ok($$delete from public.customer_steps where id = 'cs-pm2'$$, 'Maria deletes her step');
select is(pg_temp.card_column('le-1-24'), 'first_meeting', 'its cards go back to the milestone');

-- Candidates have no list -------------------------------------------------------------
select pg_temp.login('20');
select is((select count(*)::int from public.people where biz_class in ('contact', 'customer'))
  + (select count(*)::int from public.customer_cards)
  + (select count(*)::int from public.customer_moves) + (select count(*)::int from public.customer_steps), 0,
  'Beau reads no contacts, cards, moves or steps');
select throws_ok($$select public.move_customer_card('le-700-1', 'contact')$$, '42501', null,
  'and can''t move anything');
select pg_temp.logout();

select * from finish();
rollback;

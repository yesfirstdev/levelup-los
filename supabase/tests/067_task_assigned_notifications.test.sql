-- Task-assignment notifications (migration 20261117000100_task_assigned_notifications.sql):
--  * assigning an open task to another person creates a `task_assigned` inbox notification
--  * self-assignment, unassigned tasks, already-done tasks and seed/migration writes notify nobody
--  * reassigning a task away removes the old assignee's notification; assigning to someone else notifies them
--  * ticking a task marks unread assignment notifications read; deleting a task removes them
--  * blocked actors are skipped by public.notify(); works on both boards and through the agent connector.
begin;
create extension if not exists pgtap with schema extensions;
select plan(25);

create function pg_temp.login(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-0000000e100' || p_n)::uuid $$;
create function pg_temp.conn(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-0000000e200' || p_n)::uuid $$;
create function pg_temp.hash(p_text text) returns text language sql immutable as $$
  select encode(sha256(convert_to(p_text, 'utf8')), 'hex') $$;

create function pg_temp.as_login(p_n int) returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', json_build_object('sub', pg_temp.login(p_n), 'role', 'authenticated',
    'aud', 'authenticated')::text, true);
  perform set_config('app.agent_connection_id', '', true);
  perform set_config('role', 'authenticated', true);
end $$;

create function pg_temp.as_connector(p_n int, p_conn int) returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', json_build_object('sub', pg_temp.login(p_n), 'role', 'authenticated',
    'aud', 'authenticated')::text, true);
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

insert into public.workspaces (id, name) values ('tnw', 'Task Notify Team');
insert into public.people (id, workspace_id, name, biz_class, sponsor_id, business_start_date) values
  ('tnl', 'tnw', 'Lena Leader', 'ibo', null, current_date - 900),
  ('tna', 'tnw', 'Alex Apprentice', 'apprentice', 'tnl', current_date - 100),
  ('tnp', 'tnw', 'Pat Prospect', 'prospect', 'tna', null);
insert into public.people (id, workspace_id, name, biz_class, owner_id, sponsor_id) values
  ('tne', 'tnw', 'Casey List', 'contact', 'tna', 'tna');
insert into auth.users (instance_id, id, aud, role, email)
select '00000000-0000-0000-0000-000000000000', pg_temp.login(n), 'authenticated', 'authenticated', 'tn-' || n || '@test'
  from generate_series(1, 2) n;
insert into public.members (workspace_id, person_id, user_id, role) values
  ('tnw', 'tnl', pg_temp.login(1), 'leader'),
  ('tnw', 'tna', pg_temp.login(2), 'member');
insert into public.agent_connections (id, user_id, person_id, workspace_id, label, key_hash, access, revoked_at, downline_write_until) values
  (pg_temp.conn(1), pg_temp.login(1), 'tnl', 'tnw', 'Lena write', pg_temp.hash('tn-k1'), 'write', null, now() + interval '4 hours');

-- Seed / migration write (no signed-in actor): notifies nobody
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
values ('tn-seed', 'tnw', 'tnp', 'Seeded task', 'tna');
select is((select count(*)::int from public.notifications where type = 'task_assigned' and ref_id = 'tn-seed'), 0,
  'a seed or migration write creates no notification');

-- Lena assigns an open task to Alex on Alex's prospect -> Alex is notified
select pg_temp.as_login(1);
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
values ('tn-1', 'tnw', 'tnp', 'Call Pat', 'tna');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-1' and recipient_id = 'tna' and actor_id = 'tnl' and read_at is null$$), '1',
  'assigning an open task to another person creates an unread task_assigned notification');

-- Lena assigns a task to herself -> no notification
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
values ('tn-self', 'tnw', 'tnp', 'Lena self task', 'tnl');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-self'$$), '0',
  'self-assigning a task creates no notification');

-- Lena adds an unassigned task -> no notification
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
values ('tn-none', 'tnw', 'tnp', 'Unassigned task', null);
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-none'$$), '0',
  'an unassigned task creates no notification');

-- Lena inserts an already-done task assigned to Alex -> no notification
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id, done)
values ('tn-done-ins', 'tnw', 'tnp', 'Already done', 'tna', true);
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-done-ins'$$), '0',
  'inserting an already-done task creates no notification');

-- Updating an unassigned task to assign to Alex -> notifies Alex
update public.card_tasks set assignee_id = 'tna' where id = 'tn-none';
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-none' and recipient_id = 'tna' and actor_id = 'tnl'$$), '1',
  'assigning an existing task to someone else notifies them');

-- Editing only the title does not duplicate the notification
update public.card_tasks set title = 'Unassigned task renamed' where id = 'tn-none';
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-none'$$), '1',
  'editing title without changing assignee does not duplicate the notification');

-- Reassigning away from Alex to Lena removes Alex's notification and notifies nobody (self)
update public.card_tasks set assignee_id = 'tnl' where id = 'tn-none';
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-none'$$), '0',
  'reassigning away removes the previous assignee notification');

-- Reassigning back to Alex notifies Alex again
update public.card_tasks set assignee_id = 'tna' where id = 'tn-none';
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-none' and recipient_id = 'tna'$$), '1',
  'reassigning back to another person notifies them again');

-- Unassigning removes Alex's notification
update public.card_tasks set assignee_id = null where id = 'tn-none';
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-none'$$), '0',
  'clearing the assignee removes their notification');

-- Ticking tn-1 marks Alex's unread notification read
update public.card_tasks set done = true where id = 'tn-1';
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-1' and read_at is not null$$), '1',
  'ticking a task marks its unread assignment notification read');

-- Unticking and reassigning to self cleans it up; deleting a task removes its notifications
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
values ('tn-del', 'tnw', 'tnp', 'Delete me', 'tna');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-del'$$), '1',
  'notification exists before delete');
delete from public.card_tasks where id = 'tn-del';
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-del'$$), '0',
  'deleting a task removes its assignment notification');

-- Customer board card task assigned by Lena to Alex notifies Alex
insert into public.card_tasks (id, workspace_id, entry_id, title, assignee_id)
values ('tn-cust', 'tnw', 'tne', 'Send sample', 'tna');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-cust' and recipient_id = 'tna' and actor_id = 'tnl'$$), '1',
  'assigning a customer-board task to its owner notifies them');

-- Alex reads his own task_assigned notifications via RLS
select pg_temp.as_login(2);
select is((select count(*)::int from public.notifications where type = 'task_assigned' and ref_id in ('tn-1', 'tn-cust')), 2,
  'the assignee reads their own task_assigned notifications through RLS');
-- Alex assigning a task to himself on his own card creates no notification
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
values ('tn-a-self', 'tnw', 'tnp', 'My own follow-up', 'tna');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-a-self'$$), '0',
  'card owner assigning a task to themselves creates no notification');

-- Agent connector assigning a task to Alex also triggers the notification
select pg_temp.as_postgres();
select pg_temp.pretend_connector_session();
select pg_temp.as_connector(1, 1);
select ok(
  (public.agent_add_card_task('tnp', 'Agent assigned', 'recruiting', null, null, 'tna') -> 'task' ->> 'id') is not null,
  'agent_add_card_task succeeds');
select is(
  (select count(*)::int from public.notifications n where n.type = 'task_assigned'),
  0,
  'Lena does not see Alex''s notification through RLS');
select is(
  pg_temp.q($$select count(*)::text from public.notifications n join public.card_tasks t on t.id = n.ref_id
              where n.type = 'task_assigned' and t.title = 'Agent assigned' and n.recipient_id = 'tna' and n.actor_id = 'tnl'$$),
  '1',
  'agent_add_card_task assigning to the owner creates the task_assigned notification');

-- Agent updating an unassigned task to assign to Alex notifies Alex
select ok(
  (public.agent_update_card_task('tn-none', '{"assignee_id": "tna"}'::jsonb) -> 'tasks') is not null,
  'agent_update_card_task succeeds');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-none' and recipient_id = 'tna' and actor_id = 'tnl'$$), '1',
  'agent_update_card_task assigning to the owner creates the task_assigned notification');

-- Agent ticking a task marks the notification read
select ok(
  (public.agent_complete_card_task('tn-none', true) -> 'task' ->> 'done')::boolean,
  'agent_complete_card_task ticks the task');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-none' and read_at is not null$$), '1',
  'agent_complete_card_task marks the assignment notification read');

-- Blocked actor: no notification created
select pg_temp.as_postgres();
insert into public.blocks (blocker_id, blocked_id) values ('tna', 'tnl');
select pg_temp.as_login(1);
insert into public.card_tasks (id, workspace_id, person_id, title, assignee_id)
values ('tn-blocked', 'tnw', 'tnp', 'Should not notify', 'tna');
select is(pg_temp.q($$select count(*)::text from public.notifications where type = 'task_assigned' and ref_id = 'tn-blocked'$$), '0',
  'a blocked actor does not create a notification');

-- Trigger functions are not callable directly by authenticated
select is(has_function_privilege('authenticated', 'public.card_tasks_notify_after_write()', 'execute'), false,
  'trigger function is not directly executable by authenticated');

select * from finish();
rollback;

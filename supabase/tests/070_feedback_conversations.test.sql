-- Two-way feedback conversations (migration 20261119000100_feedback_conversations):
-- Outcomes (planned, implemented, not_doing, done, new) with reasons, feedback_replies
-- tight RLS (sender + app admins only; no other members/uplines/leaders; senders cannot
-- set outcomes; message length capped; immutable replies), needs_admin_reply tracking,
-- and in-app notifications via public.notify().
--
-- Seed facts: Maria (1) is the leader; Anita (2) a moderator; Jamal (4) is
-- Anita's; Beau (20) is a candidate; Admin Tester (800) is an app admin.
begin;
create extension if not exists pgtap with schema extensions;
select plan(45);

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
create function pg_temp.affected(p_sql text) returns integer language plpgsql as $$
declare
  n integer;
begin
  execute p_sql;
  get diagnostics n = row_count;
  return n;
end $$;

-- Schema & grants ---------------------------------------------------------------------
select has_table('public', 'feedback_replies', 'feedback_replies exists');
select columns_are('public', 'feedback_replies',
  array['id', 'feedback_id', 'author_id', 'author_name', 'is_admin', 'body', 'created_at']);
select ok(not has_table_privilege('anon', 'public.feedback_replies', 'select'), 'anon cannot read replies');
select ok(not has_table_privilege('anon', 'public.feedback_replies', 'insert'), 'anon cannot insert replies');
select ok(not has_table_privilege('authenticated', 'public.feedback_replies', 'update'), 'no update grant on replies');
select ok(not has_table_privilege('authenticated', 'public.feedback_replies', 'delete'), 'no delete grant on replies');
select ok(not has_column_privilege('authenticated', 'public.feedback_replies', 'is_admin', 'insert'),
  'is_admin is not client-insertable');
select ok(not has_column_privilege('authenticated', 'public.feedback', 'outcome_by', 'update'),
  'outcome_by is stamped by trigger only');
select ok(not has_column_privilege('authenticated', 'public.feedback', 'needs_admin_reply', 'update'),
  'needs_admin_reply is stamped by trigger only');

-- Seed two feedback items: one from Jamal (4) and one from candidate Beau (20) --------
select pg_temp.login('4');
insert into public.feedback (id, message)
values ('00000000-0000-4000-9000-000000000104', 'Add keyboard shortcuts to the pipeline board');

select pg_temp.login('20');
insert into public.feedback (id, message)
values ('00000000-0000-4000-9000-000000000120', 'Make the onboarding checklist easier to find');

-- Senders cannot set outcomes or reasons ----------------------------------------------
select pg_temp.login('4');
select is(
  pg_temp.affected($$update public.feedback set status = 'planned', outcome_reason = 'self-approved'
                      where id = '00000000-0000-4000-9000-000000000104'$$),
  0, 'sender cannot set outcome or reason');

-- Other members (upline Anita, leader Maria) cannot read or write in Jamal's thread ---
select pg_temp.login('2');
select is((select count(*)::int from public.feedback_replies), 0, 'upline reads zero replies');
select throws_ok($$insert into public.feedback_replies (feedback_id, body)
  values ('00000000-0000-4000-9000-000000000104', 'Anita snooping')$$,
  '42501', null, 'upline cannot reply in another member''s feedback thread');

select pg_temp.login('1');
select throws_ok($$insert into public.feedback_replies (feedback_id, body)
  values ('00000000-0000-4000-9000-000000000104', 'Leader snooping')$$,
  '42501', null, 'workspace leader cannot reply in another member''s feedback thread');

-- Admin sets an outcome with a reason -> stamps metadata & notifies sender ------------
select pg_temp.login('800');
select is(
  pg_temp.affected($$update public.feedback
                        set status = 'planned',
                            outcome_reason = '  Great idea — slated for the next release.  '
                      where id = '00000000-0000-4000-9000-000000000104'$$),
  1, 'admin sets outcome planned with reason');
select is(
  (select status || '|' || outcome_reason || '|' || outcome_by from public.feedback
    where id = '00000000-0000-4000-9000-000000000104'),
  'planned|Great idea — slated for the next release.|800',
  'outcome reason is trimmed and outcome_by is stamped');
select ok(
  (select outcome_at is not null from public.feedback
    where id = '00000000-0000-4000-9000-000000000104'),
  'outcome_at is stamped');

-- Reason over 1000 characters is refused
select throws_ok($$update public.feedback set status = 'not_doing', outcome_reason = repeat('a', 1001)
  where id = '00000000-0000-4000-9000-000000000104'$$,
  '23514', null, 'outcome_reason over 1000 chars is refused');

-- Notification was created for sender (Jamal)
select pg_temp.login('4');
select is(
  (select count(*)::int from public.notifications
    where recipient_id = '4' and type = 'feedback_outcome'
      and ref_id = '00000000-0000-4000-9000-000000000104'),
  1, 'sender receives feedback_outcome notification');

-- Admin replies -> stamps is_admin/author_name, clears needs_admin_reply, notifies sender
select pg_temp.login('800');
select lives_ok($$insert into public.feedback_replies (id, feedback_id, body)
  values ('00000000-0000-4000-9100-000000000001',
          '00000000-0000-4000-9000-000000000104',
          '  Which shortcuts would help most?  ')$$,
  'admin posts a reply');
select is(
  (select body || '|' || is_admin::text || '|' || author_id from public.feedback_replies
    where id = '00000000-0000-4000-9100-000000000001'),
  'Which shortcuts would help most?|true|800',
  'admin reply body is trimmed and is_admin=true is stamped');
select ok(
  (select length(author_name) > 0 from public.feedback_replies
    where id = '00000000-0000-4000-9100-000000000001'),
  'admin reply stamps author_name');
select is(
  (select needs_admin_reply from public.feedback where id = '00000000-0000-4000-9000-000000000104'),
  false, 'admin reply leaves needs_admin_reply false');

-- Sender sees the reply and receives feedback_reply notification
select pg_temp.login('4');
select is(
  (select count(*)::int from public.feedback_replies
    where feedback_id = '00000000-0000-4000-9000-000000000104'),
  1, 'sender reads admin reply');
select is(
  (select count(*)::int from public.notifications
    where recipient_id = '4' and type = 'feedback_reply'
      and ref_id = '00000000-0000-4000-9000-000000000104'),
  1, 'sender receives feedback_reply notification');

-- Message length & immutability checks on replies -------------------------------------
select throws_ok($$insert into public.feedback_replies (feedback_id, body)
  values ('00000000-0000-4000-9000-000000000104', '   ')$$,
  '23514', null, 'empty reply is refused');
select throws_ok($$insert into public.feedback_replies (feedback_id, body)
  values ('00000000-0000-4000-9000-000000000104', repeat('x', 2001))$$,
  '23514', null, 'reply over 2000 chars is refused');
select throws_ok($$insert into public.feedback_replies (feedback_id, author_id, body)
  values ('00000000-0000-4000-9000-000000000104', '800', 'spoofed author')$$,
  '42501', null, 'cannot spoof another author_id');
select throws_ok($$insert into public.feedback_replies (feedback_id, is_admin, body)
  values ('00000000-0000-4000-9000-000000000104', true, 'spoofed admin')$$,
  '42501', null, 'cannot pass is_admin column');
select throws_ok($$update public.feedback_replies set body = 'edited'
  where id = '00000000-0000-4000-9100-000000000001'$$,
  '42501', null, 'sender cannot edit admin reply');
select throws_ok($$delete from public.feedback_replies
  where id = '00000000-0000-4000-9100-000000000001'$$,
  '42501', null, 'sender cannot delete admin reply');

-- Sender replies back -> sets needs_admin_reply=true & notifies app admins ------------
select lives_ok($$insert into public.feedback_replies (id, feedback_id, body)
  values ('00000000-0000-4000-9100-000000000002',
          '00000000-0000-4000-9000-000000000104',
          'Arrow keys to move cards and N for new prospect!')$$,
  'sender replies back in their own thread');
select is(
  (select is_admin from public.feedback_replies where id = '00000000-0000-4000-9100-000000000002'),
  false, 'sender reply is stamped is_admin=false');
select is(
  (select needs_admin_reply from public.feedback where id = '00000000-0000-4000-9000-000000000104'),
  true, 'sender reply sets needs_admin_reply=true');

-- Other member (Anita) still sees zero replies; candidate Beau sees zero of Jamal's
select pg_temp.login('2');
select is((select count(*)::int from public.feedback_replies), 0, 'upline still reads zero replies');
select pg_temp.login('20');
select is((select count(*)::int from public.feedback_replies), 0, 'another sender reads zero of Jamal''s replies');

-- Candidate Beau CAN reply in his own thread (even though candidates are not chat_eligible)
select lives_ok($$insert into public.feedback_replies (feedback_id, body)
  values ('00000000-0000-4000-9000-000000000120', 'Thanks for looking at this!')$$,
  'candidate can reply in their own feedback thread');

-- Admin sees notification from Jamal's reply, cannot edit/delete Jamal's reply,
-- and setting implemented / not_doing clears needs_admin_reply & notifies sender ------
select pg_temp.login('800');
select is(
  (select count(*)::int from public.notifications
    where recipient_id = '800' and type = 'feedback_reply'
      and ref_id = '00000000-0000-4000-9000-000000000104'),
  1, 'app admin receives feedback_reply notification when sender replies');
select throws_ok($$update public.feedback_replies set body = 'tampered'
  where id = '00000000-0000-4000-9100-000000000002'$$,
  '42501', null, 'admin cannot edit sender''s reply');
select throws_ok($$delete from public.feedback_replies
  where id = '00000000-0000-4000-9100-000000000002'$$,
  '42501', null, 'admin cannot delete sender''s reply');

select is(
  pg_temp.affected($$update public.feedback
                        set status = 'implemented',
                            outcome_reason = 'Shipped in v1.4!'
                      where id = '00000000-0000-4000-9000-000000000104'$$),
  1, 'admin sets outcome to implemented');
select is(
  (select needs_admin_reply from public.feedback where id = '00000000-0000-4000-9000-000000000104'),
  false, 'setting outcome clears needs_admin_reply');

select is(
  pg_temp.affected($$update public.feedback
                        set status = 'not_doing',
                            outcome_reason = 'Outside the current roadmap.'
                      where id = '00000000-0000-4000-9000-000000000120'$$),
  1, 'admin sets outcome to not_doing on candidate feedback');

-- Reopening to new clears outcome metadata and does not send a spurious outcome notification
select is(
  pg_temp.affected($$update public.feedback set status = 'new'
                      where id = '00000000-0000-4000-9000-000000000120'$$),
  1, 'admin can reopen feedback back to new');
select is(
  (select outcome_reason is null and outcome_by is null and outcome_at is null
     from public.feedback where id = '00000000-0000-4000-9000-000000000120'),
  true, 'reopening to new clears outcome_reason, outcome_by and outcome_at');

-- Candidate Beau received the not_doing notification (and not a second one on reopen)
select pg_temp.login('20');
select is(
  (select count(*)::int from public.notifications
    where recipient_id = '20' and type = 'feedback_outcome'
      and ref_id = '00000000-0000-4000-9000-000000000120'),
  1, 'candidate receives feedback_outcome notification');

select pg_temp.logout();
select * from finish();
rollback;

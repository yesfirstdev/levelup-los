-- pgTAP tests for 20261121000400_people_insert_returning_fix.sql:
--   * INSERT INTO public.people ... RETURNING id succeeds via PostgREST Prefer: return=representation
--     for own contacts, visible downline contacts, and visible downline team members.
--   * Existing isolation invariants hold: crossline contacts, crossline root leaders,
--     private downline contacts (upline_privacy.contacts_access = 'private'), and candidate
--     callers remain hidden.
begin;
create extension if not exists pgtap with schema extensions;
select plan(8);

create function pg_temp.login75(p_n int) returns uuid language sql immutable as $$
  select ('00000000-0000-4000-8000-0000000750' || lpad(p_n::text, 2, '0'))::uuid $$;

create function pg_temp.as_user75(p_n int) returns void language plpgsql as $$
begin
  perform set_config('role', 'postgres', true);
  perform set_config('request.jwt.claims', json_build_object(
    'sub', pg_temp.login75(p_n), 'role', 'authenticated', 'aud', 'authenticated')::text, true);
  perform set_config('role', 'authenticated', true);
end $$;

insert into public.workspaces (id, name, timezone) values ('w75', 'Ret Team', 'America/Chicago');

insert into public.people (id, workspace_id, name, biz_class, sponsor_id, owner_id, business_start_date) values
  ('l75',  'w75', 'Leader 75',     'ibo',        null,  null,  '2024-01-01'),
  ('xr75', 'w75', 'Cross Root 75', 'ibo',        null,  null,  '2024-01-01'),
  ('a75',  'w75', 'Apprentice 75', 'apprentice', 'l75', null,  '2025-01-01'),
  ('b75',  'w75', 'Crossline 75',  'ibo',        'l75', null,  '2024-02-01'),
  ('c75',  'w75', 'Candidate 75',  'prospect',   'a75', 'a75', null),
  ('p75',  'w75', 'Private 75',    'contact',    'a75', 'a75', null),
  ('x75',  'w75', 'Cross Con 75',  'contact',    'b75', 'b75', null);

insert into auth.users (instance_id, id, aud, role, email)
select '00000000-0000-4000-8000-000000000000', pg_temp.login75(n), 'authenticated', 'authenticated', 'u75-' || n || '@test'
  from generate_series(1, 5) n;

insert into public.members (workspace_id, user_id, person_id, role) values
  ('w75', pg_temp.login75(1), 'l75', 'leader'),
  ('w75', pg_temp.login75(2), 'a75', 'member'),
  ('w75', pg_temp.login75(3), 'b75', 'member'),
  ('w75', pg_temp.login75(4), 'c75', 'member');

insert into public.upline_privacy (person_id, workspace_id, contacts_access, sales_access, recruiting_access) values
  ('a75', 'w75', 'private', 'detailed', 'private');

-- 1. Apprentice inserts own contact with RETURNING *
select pg_temp.as_user75(2);
with ins as (
  insert into public.people (id, workspace_id, name, biz_class, owner_id)
  values ('r75-own', 'w75', 'Own Ret', 'contact', 'a75')
  returning id
)
select is(
  (select id from ins),
  'r75-own',
  'INSERT ... RETURNING id succeeds for caller own contact'
);

-- 2. Apprentice inserts downline Tier-1 apprentice with RETURNING *
with ins as (
  insert into public.people (id, workspace_id, name, biz_class, sponsor_id, business_start_date)
  values ('r75-tm', 'w75', 'Down Team', 'apprentice', 'a75', '2026-01-01')
  returning id
)
select is(
  (select id from ins),
  'r75-tm',
  'INSERT ... RETURNING id succeeds for visible downline team member'
);

-- 3. Leader inserts contact for b75 (open privacy) with RETURNING *
select pg_temp.as_user75(1);
with ins as (
  insert into public.people (id, workspace_id, name, biz_class, sponsor_id)
  values ('r75-dl', 'w75', 'Open Downline', 'contact', 'b75')
  returning id
)
select is(
  (select id from ins),
  'r75-dl',
  'INSERT ... RETURNING id succeeds for upline adding contact under open downline'
);

-- 4. Security: Leader still CANNOT read Apprentice a75's private contact p75 or sibling root xr75
select is(
  (select count(*)::int from public.people where id in ('p75', 'xr75')),
  0,
  'Private downline contact and sibling root leader remain invisible to upline'
);

-- 5. Security: Apprentice a75 still CANNOT read crossline b75's contact x75
select pg_temp.as_user75(2);
select is(
  (select count(*)::int from public.people where id = 'x75'),
  0,
  'Crossline contact remains invisible under new SELECT policy'
);

-- 6. Security: Crossline b75 CANNOT read a75 contacts (existing or newly inserted)
insert into public.people (id, workspace_id, name, biz_class, owner_id)
values ('r75-hidden', 'w75', 'Hidden From Cross', 'contact', 'a75');
select pg_temp.as_user75(3);
select is(
  (select count(*)::int from public.people where id in ('p75', 'r75-own', 'r75-hidden')),
  0,
  'Crossline IBO cannot read any contacts owned by another branch'
);

-- 7. Security: Candidate c75 sees ONLY self and cannot read any other row
select pg_temp.as_user75(4);
select is(
  (select string_agg(id, ',' order by id) from public.people),
  'c75',
  'Candidate caller sees strictly self under new SELECT policy'
);

-- 8. Security: Authenticated user with no members row sees 0 rows
select pg_temp.as_user75(5);
select is(
  (select count(*)::int from public.people),
  0,
  'Unregistered authenticated user without members row sees 0 rows'
);

select * from finish();
rollback;

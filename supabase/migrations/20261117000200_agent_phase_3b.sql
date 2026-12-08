-- Fork port of upstream 20261117000200_agent_phase_3b.sql; existing hosted migrations remain unchanged.
-- Agent connector, part 3b (plan: docs/plans/agent-connector-2026-11-14.md):
--
-- New tools (each one `agent_*` SECURITY INVOKER function here, one entry in
-- supabase/functions/agent/tools.ts, tests in pgTAP 043, 047, 068 and vitest):
--   list_pipeline_columns   columns on the recruiting board an agent may move a prospect to (short of Registered)
--   move_pipeline_card      move a visible prospect's recruiting card via move_pipeline_card(), never Registered or after
--   add_customer            add a customer owned by the connected person
--   update_customer         update a customer's contact fields (vCard: full_name, phone, email, location, notes)
--   log_check_in            log a manual check-in with a visible person in public.contacts
--   list_check_ins          list check-ins from public.contacts (optional person and date window)
-- Changed tools: whoami (`can` includes the six new tools).
--
-- Every tool runs as the person (`set local role authenticated`), so row-level security decides
-- what they may see and change. Never read or written: IBO#, LTD#. Never written: stage/biz_class,
-- sponsor, owner, business_start_date, pipeline_stage, stage_history, tags, monthly_volume,
-- ditto_since. No deletes, and never a move into Registered or a step after it.

-- ---------------------------------------------------------------------------
-- whoami: add the six phase 3b tools to `can`
-- ---------------------------------------------------------------------------

create or replace function public.agent_whoami() returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_out jsonb;
  v_read constant text[] := array['whoami', 'list_prospects', 'list_team', 'list_customers', 'get_person',
                                  'list_upcoming_events', 'export_events_ics', 'list_learning',
                                  'list_cards', 'get_card', 'list_card_tasks',
                                  'list_pipeline_columns', 'list_check_ins'];
  v_write constant text[] := array['add_prospect', 'update_prospect', 'update_my_profile', 'log_learning',
                                   'set_event_answer', 'add_card_task', 'update_card_task', 'complete_card_task',
                                   'add_card_note', 'move_pipeline_card', 'add_customer', 'update_customer',
                                   'log_check_in'];
begin
  select * into c from agent_private.ctx(false);
  select jsonb_build_object(
           'person', jsonb_build_object(
             'id', p.id,
             'name', p.name,
             'stage', public.effective_biz_class(p.biz_class, p.business_start_date)),
           'team_role', (select m.role from public.members m
                          where m.user_id = auth.uid() and m.person_id = c.person_id limit 1),
           'team', (select w.name from public.workspaces w where w.id = c.workspace_id),
           'today', app_private.workspace_today(c.workspace_id),
           'access', c.access,
           'can', to_jsonb(case when c.access = 'write' then v_read || v_write else v_read end),
           'team_size', (select count(*)::int from agent_private.team(c.person_id)),
           'open_tasks', (select count(*)::int
                            from public.card_tasks t
                            left join public.people cp on cp.id = t.person_id
                            left join public.list_entries ce on ce.id = t.entry_id
                           where not t.done
                             and (t.assignee_id = c.person_id
                                  or (t.assignee_id is null and coalesce(cp.sponsor_id, ce.owner_id) = c.person_id))))
    into v_out
    from public.people p where p.id = c.person_id;
  perform agent_private.audit(c.connection_id, 'whoami', '{}'::jsonb, 'ok');
  return v_out;
end
$$;

-- ---------------------------------------------------------------------------
-- list_pipeline_columns
-- ---------------------------------------------------------------------------

-- The recruiting board columns that move_pipeline_card accepts (every column short of Registered,
-- plus the outcome columns), in board order, using the caller's effective stage names. Optional
-- person_id: a prospect (uses their sponsor's board) or a visible registered member (their board);
-- omitted = the caller's own board.
create function public.agent_list_pipeline_columns(p_person_id text default null) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('person_id', p_person_id);
  v_pid text := nullif(btrim(coalesce(p_person_id, '')), '');
  v_p record;
  v_owner text;
  v_owner_name text;
  v_cols jsonb;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  if v_pid is not null then
    select p.id, p.biz_class, p.sponsor_id into v_p from public.people p where p.id = v_pid;
    if not found then
      perform agent_private.audit(c.connection_id, 'list_pipeline_columns', v_args,
                                  'refused: no such person among the visible ones');
      return jsonb_build_object('error', 'No such person among the people you can see.');
    end if;
    if v_p.biz_class = 'customer' then
      perform agent_private.audit(c.connection_id, 'list_pipeline_columns', v_args,
                                  'refused: customer has no recruiting board');
      return jsonb_build_object('error', 'Customers are not on the recruiting board.');
    end if;
    v_owner := case when v_p.biz_class = 'prospect' then coalesce(v_p.sponsor_id, c.person_id) else v_p.id end;
  else
    v_owner := c.person_id;
  end if;

  select n.name into v_owner_name from agent_private.card_names(array[v_owner]) n limit 1;
  with sn as (
    select s.stage_key, s.name from public.effective_stage_names(true) s where s.pipeline = 'recruiting'
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', bc.id,
           'name', coalesce(sn.name, bc.label),
           'band', bc.band,
           'kind', bc.kind) order by bc.ord), '[]'::jsonb)
    into v_cols
    from app_private.board_columns('recruiting', v_owner) bc
    left join sn on sn.stage_key = bc.id
   where bc.band <> 'registered';

  v_out := jsonb_build_object(
    'board', 'recruiting',
    'owner', jsonb_build_object('id', v_owner, 'full_name', v_owner_name),
    'columns', v_cols);
  perform agent_private.audit(c.connection_id, 'list_pipeline_columns', v_args,
                              jsonb_array_length(v_cols) || ' columns');
  return v_out;
end
$$;

-- ---------------------------------------------------------------------------
-- move_pipeline_card
-- ---------------------------------------------------------------------------

-- Move a visible prospect's recruiting card to another column short of Registered (or an outcome),
-- through public.move_pipeline_card(). Never moves into Registered or a step after it, and never
-- moves a registered person or a customer.
create function public.agent_move_pipeline_card(p_person_id text, p_to_column text) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('person_id', p_person_id, 'to_column', p_to_column);
  v_pid text := nullif(btrim(coalesce(p_person_id, '')), '');
  v_to text := nullif(btrim(coalesce(p_to_column, '')), '');
  v_p record;
  v_owner text;
  v_band text;
  v_card record;
  v_had_card boolean := false;
  v_old_col text;
  v_problem text;
  v_stamp jsonb;
  v_doc jsonb;
begin
  select * into c from agent_private.ctx(true);
  if v_pid is null or char_length(v_pid) > 100 then
    v_problem := 'person_id is required (at most 100 characters).';
  elsif v_to is null or char_length(v_to) > 100 then
    v_problem := 'to_column is required (at most 100 characters).';
  else
    select p.id, p.name, p.biz_class, p.sponsor_id into v_p from public.people p where p.id = v_pid;
    if not found then
      v_problem := 'No such prospect among the people you can see.';
    elsif v_p.biz_class <> 'prospect' then
      v_problem := 'Only prospects can be moved through this connector (never registered people or customers).';
    end if;
  end if;

  if v_problem is null then
    v_owner := coalesce(v_p.sponsor_id, c.person_id);
    if v_to = 'registered' then
      v_problem := 'Moving a prospect to Registered (or a step after it) is not allowed through this connector: register them in the app.';
    else
      v_band := case
        when v_to in ('contact', 'first_meeting', 'first_plan') then v_to
        when v_to = 'not_contacted' then 'start'
        when v_to in ('referral_source', 'not_interested', 'do_not_contact') then 'out'
      end;
      if v_band is null then
        select s.band into v_band from public.pipeline_steps s
         where s.id = v_to and s.workspace_id = c.workspace_id
           and (s.owner_id in (select sc.person_id from public.sponsor_chain(v_owner) sc)
                or s.owner_id in (select public.my_chain_ids()));
      end if;
      if v_band = 'registered' then
        v_problem := 'Moving a prospect to Registered (or a step after it) is not allowed through this connector: register them in the app.';
      elsif v_band is null then
        v_problem := 'That column is not on this board. Use list_pipeline_columns to see the columns on the recruiting board.';
      end if;
    end if;
  end if;

  if v_problem is null then
    select k.column_id, k.dropped_at into v_card from public.pipeline_cards k where k.person_id = v_pid;
    v_had_card := found;
    if v_had_card and v_card.dropped_at is not null then
      v_problem := 'That card is off the board.';
    end if;
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was moved.');
  end if;

  v_old_col := case when v_had_card then v_card.column_id end;
  v_stamp := agent_private.card_stamp('recruiting', v_pid);

  if v_had_card and v_card.column_id = v_to then
    select d into v_doc from agent_private.card_docs(array['recruiting'], array[v_pid], c.person_id, c.workspace_id, 0) d;
    perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, 'already in ' || v_to,
                                v_stamp || jsonb_build_object('column_id', v_old_col),
                                v_stamp || jsonb_build_object('column_id', v_to));
    return v_doc || jsonb_build_object('from_column', v_old_col, 'note', 'That card is already in that column.');
  end if;

  perform public.move_pipeline_card(v_pid, v_to);
  select d into v_doc from agent_private.card_docs(array['recruiting'], array[v_pid], c.person_id, c.workspace_id, 0) d;
  perform agent_private.audit(c.connection_id, 'move_pipeline_card', v_args, 'moved to ' || v_to,
                              v_stamp || jsonb_build_object('column_id', v_old_col),
                              v_stamp || jsonb_build_object('column_id', v_to));
  return v_doc || jsonb_build_object('from_column', v_old_col);
end
$$;

-- ---------------------------------------------------------------------------
-- add_customer
-- ---------------------------------------------------------------------------

-- Add a customer owned by the connected person. Contact fields follow vCard (RFC 6350): full_name,
-- phone, email, location, notes. Customers are private to their owner.
create function public.agent_add_customer(
  p_full_name text, p_phone text default null, p_email text default null,
  p_location text default null, p_notes text default null) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_id text := gen_random_uuid()::text;
  v_args jsonb := jsonb_build_object('full_name', p_full_name, 'phone', p_phone, 'email', p_email,
                                     'location', p_location, 'notes', p_notes);
  v_problem text;
  v_out jsonb;
  v_audit jsonb;
begin
  select * into c from agent_private.ctx(true);
  if p_full_name is null or btrim(p_full_name) = '' or char_length(p_full_name) > 120 then
    v_problem := 'full_name of 1 to 120 characters is required.';
  elsif char_length(coalesce(p_phone, '')) > 40 then
    v_problem := 'phone must be at most 40 characters.';
  elsif char_length(coalesce(p_email, '')) > 200 then
    v_problem := 'email must be at most 200 characters.';
  elsif char_length(coalesce(p_location, '')) > 200 then
    v_problem := 'location must be at most 200 characters.';
  elsif char_length(coalesce(p_notes, '')) > 4000 then
    v_problem := 'notes must be at most 4000 characters.';
  end if;
  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'add_customer', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was added.');
  end if;

  -- Chosen id and no RETURNING (same as agent_add_prospect).
  insert into public.people (id, workspace_id, name, biz_class, owner_id, phone, email, location, notes)
  values (v_id, c.workspace_id, btrim(p_full_name), 'customer', c.person_id,
          nullif(btrim(coalesce(p_phone, '')), ''),
          nullif(btrim(coalesce(p_email, '')), ''),
          nullif(btrim(coalesce(p_location, '')), ''),
          nullif(btrim(coalesce(p_notes, '')), ''));

  select jsonb_build_object('id', p.id, 'full_name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id, 'owner_name', o.name),
         jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id)
    into v_out, v_audit
    from public.people p left join public.people o on o.id = p.owner_id
   where p.id = v_id;

  perform agent_private.audit(c.connection_id, 'add_customer', v_args, 'created ' || v_id, null, v_audit);
  return v_out;
end
$$;

-- ---------------------------------------------------------------------------
-- update_customer
-- ---------------------------------------------------------------------------

-- Change a customer's full_name, phone, email, location or notes (owned by the connected person).
-- Any other key in the patch is rejected by name and nothing changes.
create function public.agent_update_customer(p_id text, p_patch jsonb) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('id', p_id, 'patch', p_patch);
  v_allowed constant text[] := array['full_name', 'phone', 'email', 'location', 'notes'];
  v_bad text;
  v_key text;
  v_max int;
  v_old jsonb;
  v_new jsonb;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(true);
  if p_patch is null or jsonb_typeof(p_patch) <> 'object' or p_patch = '{}'::jsonb then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: empty patch');
    return jsonb_build_object('error', 'Nothing to change: give at least one of full_name, phone, email, location, notes.');
  end if;
  select string_agg('"' || left(k, 40) || '"', ', ' order by k) into v_bad
    from jsonb_object_keys(p_patch) k where not (k = any (v_allowed));
  if v_bad is not null then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args,
                                left('refused: field ' || v_bad || ' is not allowed', 500));
    return jsonb_build_object('error',
      'Only full_name, phone, email, location and notes can be changed; ' || v_bad || ' cannot. Nothing was changed.');
  end if;
  for v_key in select jsonb_object_keys(p_patch) loop
    v_max := case v_key when 'full_name' then 120 when 'phone' then 40 when 'email' then 200
                        when 'location' then 200 else 4000 end;
    if jsonb_typeof(p_patch -> v_key) not in ('string', 'null')
       or (v_key = 'full_name' and (jsonb_typeof(p_patch -> 'full_name') <> 'string' or btrim(p_patch ->> 'full_name') = ''))
       or char_length(coalesce(p_patch ->> v_key, '')) > v_max then
      perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: bad value for ' || v_key);
      return jsonb_build_object('error',
        '"' || v_key || '" must be text of at most ' || v_max || ' characters or null (full_name cannot be empty or null). Nothing was changed.');
    end if;
  end loop;

  select jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes)
    into v_old
    from public.people p
   where p.id = p_id and p.biz_class = 'customer' and p.owner_id = c.person_id;
  if v_old is null then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: no such customer among your customers');
    return jsonb_build_object('error', 'No such customer among your customers. Nothing was changed.');
  end if;

  update public.people p set
    name = case when p_patch ? 'full_name' then btrim(p_patch ->> 'full_name') else p.name end,
    phone = case when p_patch ? 'phone' then nullif(btrim(p_patch ->> 'phone'), '') else p.phone end,
    email = case when p_patch ? 'email' then nullif(btrim(p_patch ->> 'email'), '') else p.email end,
    location = case when p_patch ? 'location' then nullif(btrim(p_patch ->> 'location'), '') else p.location end,
    notes = case when p_patch ? 'notes' then nullif(btrim(p_patch ->> 'notes'), '') else p.notes end,
    last_updated_at = now()
   where p.id = p_id and p.biz_class = 'customer' and p.owner_id = c.person_id
  returning jsonb_build_object('id', p.id, 'name', p.name, 'phone', p.phone, 'email', p.email,
                               'location', p.location, 'notes', p.notes)
    into v_new;
  if v_new is null then
    perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'refused: not allowed to change that customer');
    return jsonb_build_object('error', 'You are not allowed to change that customer. Nothing was changed.');
  end if;

  select jsonb_build_object('id', p.id, 'full_name', p.name, 'phone', p.phone, 'email', p.email,
                            'location', p.location, 'notes', p.notes, 'owner_id', p.owner_id, 'owner_name', o.name)
    into v_out
    from public.people p left join public.people o on o.id = p.owner_id
   where p.id = p_id;

  perform agent_private.audit(c.connection_id, 'update_customer', v_args, 'updated ' || p_id, v_old, v_new);
  return v_out;
end
$$;

-- ---------------------------------------------------------------------------
-- log_check_in
-- ---------------------------------------------------------------------------

-- Log ONE manual check-in in public.contacts with a visible person (a prospect, team member or
-- customer; never yourself). date defaults to the team's today, not in the future and not before
-- 2000-01-01. Not deduplicated.
create function public.agent_log_check_in(
  p_person_id text, p_note text default null, p_date date default null) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_args jsonb := jsonb_build_object('person_id', p_person_id, 'note', p_note, 'date', p_date);
  v_pid text := nullif(btrim(coalesce(p_person_id, '')), '');
  v_today date;
  v_date date;
  v_note text := nullif(btrim(coalesce(p_note, '')), '');
  v_p record;
  v_me_name text;
  v_id text := gen_random_uuid()::text;
  v_at timestamptz;
  v_problem text;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(true);
  v_today := app_private.workspace_today(c.workspace_id);
  v_date := coalesce(p_date, v_today);

  if v_pid is null or char_length(v_pid) > 100 then
    v_problem := 'person_id is required (at most 100 characters).';
  elsif v_pid = c.person_id then
    v_problem := 'You cannot log a check-in with yourself.';
  elsif char_length(coalesce(p_note, '')) > 2000 then
    v_problem := 'note must be at most 2000 characters.';
  elsif v_date > v_today then
    v_problem := 'date must not be in the future (the team''s today is ' || v_today || ').';
  elsif v_date < date '2000-01-01' then
    v_problem := 'date must be 2000-01-01 or later.';
  else
    select p.id, p.name into v_p from public.people p where p.id = v_pid;
    if not found then
      v_problem := 'No such person among the people you can see.';
    end if;
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'log_check_in', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem || ' Nothing was logged.');
  end if;

  insert into public.contacts (id, workspace_id, person_id, by_id, date, note, source)
  values (v_id, c.workspace_id, v_pid, c.person_id, v_date, v_note, 'manual');

  select k.created_at into v_at from public.contacts k where k.id = v_id;
  select p.name into v_me_name from public.people p where p.id = c.person_id;

  v_out := jsonb_build_object(
    'id', v_id,
    'person', jsonb_build_object('id', v_p.id, 'full_name', v_p.name),
    'by', jsonb_build_object('id', c.person_id, 'full_name', v_me_name),
    'date', v_date,
    'note', v_note,
    'source', 'manual',
    'created_at', agent_private.fmt_utc(v_at));

  perform agent_private.audit(c.connection_id, 'log_check_in', v_args, 'logged check-in ' || v_id, null,
                              jsonb_build_object('id', v_p.id, 'name', v_p.name, 'check_in_id', v_id, 'date', v_date));
  return v_out;
end
$$;

-- ---------------------------------------------------------------------------
-- list_check_ins
-- ---------------------------------------------------------------------------

-- Check-ins from public.contacts for visible people, newest first. With person_id and no dates,
-- lists all check-ins with that person (paged); otherwise defaults to the last 30 days ending on
-- the team's today (at most 367 days).
create function public.agent_list_check_ins(
  p_person_id text default null, p_from date default null, p_until date default null,
  p_limit int default 50, p_offset int default 0) returns jsonb
language plpgsql
volatile
security invoker
set search_path = ''
as $$
declare
  c record;
  v_pid text := nullif(btrim(coalesce(p_person_id, '')), '');
  v_limit int := least(greatest(coalesce(p_limit, 50), 1), 200);
  v_offset int := greatest(coalesce(p_offset, 0), 0);
  v_args jsonb := jsonb_build_object('person_id', p_person_id, 'from', p_from, 'until', p_until,
                                     'limit', v_limit, 'offset', v_offset);
  v_today date;
  v_from date;
  v_until date;
  v_problem text;
  v_res jsonb;
  v_total int;
  v_note text;
  v_out jsonb;
begin
  select * into c from agent_private.ctx(false);
  v_today := app_private.workspace_today(c.workspace_id);

  if v_pid is not null then
    if char_length(v_pid) > 100 then
      v_problem := 'person_id must be at most 100 characters.';
    elsif not exists (select 1 from public.people p where p.id = v_pid) then
      v_problem := 'No such person among the people you can see.';
    end if;
  end if;

  if v_problem is null and (v_pid is null or p_from is not null or p_until is not null) then
    v_until := coalesce(p_until, case when p_from is null or p_from <= v_today then v_today else p_from end);
    v_from := coalesce(p_from, v_until - 29);
    if v_from < date '2000-01-01' or v_until > date '2100-01-01' then
      v_problem := 'from and until must be dates between 2000-01-01 and 2100-01-01.';
    elsif v_until < v_from then
      v_problem := 'until must not be before from.';
    elsif v_until - v_from > 366 then
      v_problem := 'the window can be at most 367 days.';
    end if;
  end if;

  if v_problem is not null then
    perform agent_private.audit(c.connection_id, 'list_check_ins', v_args, left('refused: ' || v_problem, 500));
    return jsonb_build_object('error', v_problem);
  end if;

  with hits as (
    select k.id, k.person_id, k.by_id, k.date, k.note, k.source, k.created_at
      from public.contacts k
     where (v_pid is null or k.person_id = v_pid)
       and (v_from is null or k.date between v_from and v_until)
  ), page as (
    select * from hits order by date desc, created_at desc, id desc limit v_limit offset v_offset
  ), nm as (
    select * from agent_private.card_names(array(
      select g.person_id from page g
      union select g.by_id from page g where g.by_id is not null))
  )
  select jsonb_build_object(
           'total', (select count(*)::int from hits),
           'rows', coalesce((
             select jsonb_agg(jsonb_build_object(
                      'id', g.id,
                      'person', jsonb_build_object('id', g.person_id, 'full_name', (select n.name from nm n where n.id = g.person_id)),
                      'by', case when g.by_id is null then null
                                 else jsonb_build_object('id', g.by_id, 'full_name', (select n.name from nm n where n.id = g.by_id)) end,
                      'date', g.date,
                      'note', g.note,
                      'source', g.source,
                      'created_at', agent_private.fmt_utc(g.created_at))
                    order by g.date desc, g.created_at desc, g.id desc)
               from page g), '[]'::jsonb))
    into v_res;

  v_total := (v_res ->> 'total')::int;
  v_note := case
    when v_total = 0 and v_from is not null then 'No check-ins in that date range. Use log_check_in to record one.'
    when v_total = 0 then 'No check-ins logged yet. Use log_check_in to record one.'
    when jsonb_array_length(v_res -> 'rows') = 0 then 'offset is past the last check-in (total ' || v_total || ').'
  end;

  v_out := jsonb_build_object('total', v_total, 'limit', v_limit, 'offset', v_offset, 'check_ins', v_res -> 'rows')
           || case when v_from is not null then jsonb_build_object('from', v_from, 'until', v_until) else '{}'::jsonb end
           || case when v_note is not null then jsonb_build_object('note', v_note) else '{}'::jsonb end;

  perform agent_private.audit(c.connection_id, 'list_check_ins', v_args,
                              jsonb_array_length(v_res -> 'rows') || ' of ' || v_total || ' rows');
  return v_out;
end
$$;

-- ---------------------------------------------------------------------------
-- Permissions: authenticated only (reached through the connector)
-- ---------------------------------------------------------------------------

revoke all on function
  public.agent_list_pipeline_columns(text),
  public.agent_move_pipeline_card(text, text),
  public.agent_add_customer(text, text, text, text, text),
  public.agent_update_customer(text, jsonb),
  public.agent_log_check_in(text, text, date),
  public.agent_list_check_ins(text, date, date, int, int)
  from public, anon, service_role;
grant execute on function
  public.agent_list_pipeline_columns(text),
  public.agent_move_pipeline_card(text, text),
  public.agent_add_customer(text, text, text, text, text),
  public.agent_update_customer(text, jsonb),
  public.agent_log_check_in(text, text, date),
  public.agent_list_check_ins(text, date, date, int, int)
  to authenticated;

-- Two-way feedback conversations (extends migration 20261016002500_feedback).
--
-- Why a dedicated `feedback_replies` table + the existing `notifications` table
-- (instead of `conversations`/`messages`):
--   * Candidates can send feedback, while team chat requires `chat_eligible()`.
--   * Feedback stays available when a team switches the `chats` feature off.
--   * App admins reply across workspaces, whereas `conversations` are single-
--     workspace and moderated by workspace leaders/moderators.
--   * Reusing `public.notifications` (via `public.notify()`) gives senders and
--     admins native Inbox notifications, unread badges and realtime delivery.

-- ---------------------------------------------------------------------------
-- 1. Extend public.feedback with outcomes, reason and reply tracking
-- ---------------------------------------------------------------------------

alter table public.feedback drop constraint feedback_status_valid;
alter table public.feedback add constraint feedback_status_valid
  check (status in ('new', 'planned', 'implemented', 'not_doing', 'done'));

alter table public.feedback
  add column outcome_reason text
    constraint feedback_outcome_reason_length
      check (outcome_reason is null or char_length(btrim(outcome_reason)) between 1 and 1000),
  add column outcome_by text references public.people (id) on delete set null,
  add column outcome_at timestamptz,
  add column needs_admin_reply boolean not null default false,
  add column last_reply_at timestamptz;

comment on table public.feedback is
  'Change requests people send from the app, with outcomes, reasons and two-way replies (`feedback_replies`). Senders read their own; app admins read all and set status/outcomes.';

-- App admins may update status and outcome_reason only (the existing RLS
-- update policy restricts updates to is_app_admin()). Metadata columns
-- (outcome_by, outcome_at, needs_admin_reply, last_reply_at) are stamped by
-- triggers only.
revoke update on public.feedback from authenticated;
grant update (status, outcome_reason) on public.feedback to authenticated;

-- ---------------------------------------------------------------------------
-- 2. Extend public.notifications for feedback replies and outcomes
-- ---------------------------------------------------------------------------

alter table public.notifications drop constraint notifications_type_check;
alter table public.notifications add constraint notifications_type_check
  check (type in (
    'mention', 'reply', 'announcement_draft', 'announcement_posted', 'report',
    'event_post', 'win', 'checkin_logged', 'reaction',
    'stat_request', 'stat_request_answered', 'task_assigned',
    'feedback_reply', 'feedback_outcome'
  ));

-- ---------------------------------------------------------------------------
-- 3. public.feedback_replies table and tight RLS
-- ---------------------------------------------------------------------------

create table public.feedback_replies (
  id uuid primary key default gen_random_uuid(),
  feedback_id uuid not null references public.feedback (id) on delete cascade,
  author_id text default public.current_person_id()
    references public.people (id) on delete set null,
  -- Stamped by trigger from people.name so cross-workspace senders/admins see
  -- each other's names without opening `people` RLS.
  author_name text not null default ''
    constraint feedback_reply_author_name_len check (char_length(author_name) <= 120),
  -- Stamped by trigger from is_app_admin(); never client-writable.
  is_admin boolean not null default false,
  body text not null
    constraint feedback_reply_body_length check (char_length(btrim(body)) between 1 and 2000),
  created_at timestamptz not null default now()
);
comment on table public.feedback_replies is
  'Replies on a feedback item. Only the feedback sender and app admins may read or insert. Immutable: no updates or deletes.';

create index feedback_replies_feedback_created_idx
  on public.feedback_replies (feedback_id, created_at asc);

-- Helper: may the signed-in caller read and reply on this feedback item?
-- SECURITY DEFINER so policies on feedback_replies do not depend on nested RLS.
create function public.can_access_feedback(p_feedback_id uuid) returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select (select public.is_app_admin())
      or exists (
           select 1
             from public.feedback f
            where f.id = p_feedback_id
              and f.workspace_id = (select public.current_workspace_id())
              and f.person_id = (select public.current_person_id())
         );
$$;
revoke all on function public.can_access_feedback(uuid) from public, anon;
grant execute on function public.can_access_feedback(uuid) to authenticated;

alter table public.feedback_replies enable row level security;

create policy "sender or app admin reads feedback replies" on public.feedback_replies
  for select to authenticated
  using (public.can_access_feedback(feedback_id));

create policy "sender or app admin replies to feedback" on public.feedback_replies
  for insert to authenticated
  with check (
    author_id is not null
    and author_id = (select public.current_person_id())
    and public.can_access_feedback(feedback_id)
  );

-- No update or delete policy and no update/delete grant: replies are append-only.
revoke all on public.feedback_replies from public, anon, authenticated;
grant select on public.feedback_replies to authenticated;
grant insert (id, feedback_id, author_id, body) on public.feedback_replies to authenticated;

-- ---------------------------------------------------------------------------
-- 4. Triggers: outcome stamping, reply stamping, needs-reply tracking & notify
-- ---------------------------------------------------------------------------

create function public.feedback_before_update() returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_reason text;
begin
  if new.status is distinct from old.status
     or new.outcome_reason is distinct from old.outcome_reason then
    v_reason := nullif(btrim(coalesce(new.outcome_reason, '')), '');
    if new.status = 'new' then
      new.outcome_reason := null;
      new.outcome_by := null;
      new.outcome_at := null;
    else
      new.outcome_reason := v_reason;
      new.outcome_by := public.current_person_id();
      new.outcome_at := now();
    end if;
    -- An admin triaging or setting an outcome satisfies any pending reply flag.
    new.needs_admin_reply := false;
  end if;
  return new;
end
$$;

create trigger feedback_before_update
  before update on public.feedback
  for each row execute function public.feedback_before_update();

create function public.feedback_after_update() returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if new.status in ('planned', 'implemented', 'not_doing', 'done')
     and (new.status is distinct from old.status
          or new.outcome_reason is distinct from old.outcome_reason) then
    perform public.notify(
      new.person_id,
      'feedback_outcome',
      public.current_person_id(),
      null,
      null,
      new.id::text
    );
  end if;
  return new;
end
$$;

create trigger feedback_after_update
  after update on public.feedback
  for each row execute function public.feedback_after_update();

create function public.feedback_replies_before_insert() returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_name text;
begin
  new.body := btrim(new.body);
  -- Stamp is_admin and author_name server-side for signed-in sessions so
  -- neither can be spoofed, and cross-workspace readers still see the name.
  -- author_id is defaulted to current_person_id() and enforced by RLS so a
  -- spoofed author_id is rejected with 42501 rather than silently rewritten.
  if auth.uid() is not null then
    new.is_admin := coalesce(public.is_app_admin(), false);
    select p.name into v_name from public.people p where p.id = public.current_person_id();
    new.author_name := left(coalesce(nullif(btrim(v_name), ''), 'Unknown'), 120);
  elsif new.author_id is not null and coalesce(btrim(new.author_name), '') = '' then
    select p.name into v_name from public.people p where p.id = new.author_id;
    new.author_name := left(coalesce(nullif(btrim(v_name), ''), 'Unknown'), 120);
  end if;
  return new;
end
$$;

create trigger feedback_replies_before_insert
  before insert on public.feedback_replies
  for each row execute function public.feedback_replies_before_insert();

create function public.feedback_replies_after_insert() returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_sender text;
  v_admin text;
begin
  select f.person_id into v_sender
    from public.feedback f
   where f.id = new.feedback_id;

  if new.is_admin then
    update public.feedback
       set needs_admin_reply = false,
           last_reply_at = new.created_at
     where id = new.feedback_id;

    perform public.notify(
      v_sender,
      'feedback_reply',
      new.author_id,
      null,
      null,
      new.feedback_id::text,
      new.created_at
    );
  else
    update public.feedback
       set needs_admin_reply = true,
           last_reply_at = new.created_at
     where id = new.feedback_id;

    for v_admin in
      select distinct m.person_id
        from public.app_admins a
        join public.members m on m.user_id = a.user_id
       where m.person_id is not null
    loop
      perform public.notify(
        v_admin,
        'feedback_reply',
        new.author_id,
        null,
        null,
        new.feedback_id::text,
        new.created_at
      );
    end loop;
  end if;

  return new;
end
$$;

create trigger feedback_replies_after_insert
  after insert on public.feedback_replies
  for each row execute function public.feedback_replies_after_insert();

revoke all on function
  public.feedback_before_update(),
  public.feedback_after_update(),
  public.feedback_replies_before_insert(),
  public.feedback_replies_after_insert()
  from public, anon, authenticated;

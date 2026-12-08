-- Task-assignment notifications (plan: docs/plans/agent-connector-2026-11-14.md, phase 4).
--
-- When someone assigns an open pipeline card task to someone else (in the app or through an AI
-- agent), the assignee receives a `task_assigned` inbox notification (`ref_id` = the task's id).
-- Self-assignments are ignored by public.notify(); migrations and seed writes have no signed-in
-- actor (current_person_id() is null) and notify nobody. Reassigning a task away from someone
-- removes their notification; completing a task marks its unread notification read; deleting a
-- task removes its notifications.

-- ---------------------------------------------------------------------------
-- Notification type
-- ---------------------------------------------------------------------------

alter table public.notifications drop constraint notifications_type_check;
alter table public.notifications add constraint notifications_type_check check (type in (
  'mention', 'reply', 'announcement_draft', 'announcement_posted', 'report',
  'event_post', 'win', 'checkin_logged', 'reaction',
  'stat_request', 'stat_request_answered', 'task_assigned'
));

-- ---------------------------------------------------------------------------
-- Triggers on card_tasks
-- ---------------------------------------------------------------------------

create function public.card_tasks_notify_after_write() returns trigger
language plpgsql security definer set search_path = ''
as $$
declare
  v_actor text := public.current_person_id();
begin
  -- Migrations and seed writes have no signed-in actor.
  if v_actor is null then
    return new;
  end if;

  if tg_op = 'INSERT' then
    if not new.done and new.assignee_id is not null and new.assignee_id <> v_actor then
      perform public.notify(new.assignee_id, 'task_assigned', v_actor, null, null, new.id, new.created_at);
    end if;
    return new;
  end if;

  -- UPDATE: drop any stale notification if the task moved off the previous assignee.
  if old.assignee_id is not null and old.assignee_id is distinct from new.assignee_id then
    delete from public.notifications
     where type = 'task_assigned' and ref_id = new.id and recipient_id = old.assignee_id;
  end if;

  -- Newly assigned to someone else on an open task: notify them.
  if not new.done and new.assignee_id is not null and new.assignee_id <> v_actor
     and new.assignee_id is distinct from old.assignee_id then
    delete from public.notifications
     where type = 'task_assigned' and ref_id = new.id and recipient_id = new.assignee_id;
    perform public.notify(new.assignee_id, 'task_assigned', v_actor, null, null, new.id, new.updated_at);
  end if;

  -- Ticking a task marks its unread assignment notifications read.
  if new.done and not old.done then
    update public.notifications
       set read_at = coalesce(new.done_at, now())
     where type = 'task_assigned' and ref_id = new.id and read_at is null;
  end if;

  return new;
end;
$$;

create trigger card_tasks_notify_after_write after insert or update on public.card_tasks
  for each row execute function public.card_tasks_notify_after_write();

create function public.card_tasks_notify_after_delete() returns trigger
language plpgsql security definer set search_path = ''
as $$
begin
  delete from public.notifications where type = 'task_assigned' and ref_id = old.id;
  return old;
end;
$$;

create trigger card_tasks_notify_after_delete after delete on public.card_tasks
  for each row execute function public.card_tasks_notify_after_delete();

revoke execute on function public.card_tasks_notify_after_write() from public, anon, authenticated;
revoke execute on function public.card_tasks_notify_after_delete() from public, anon, authenticated;

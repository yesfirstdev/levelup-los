-- Fork port of upstream 20261121000400_people_insert_returning_fix.sql; existing hosted migrations remain unchanged.
-- Fix INSERT ... RETURNING * (PostgREST Prefer: return=representation) on public.people.
--
-- public.visible_person_ids() is STABLE and queries public.people, so inside
-- an INSERT ... RETURNING statement it sees only the pre-statement snapshot and
-- cannot see the newly inserted row.
--
-- Keep visible_person_ids() STABLE (fast InitPlan for existing rows), and add a
-- SECURITY DEFINER helper evaluated only as a fallback when `id` is not already
-- in visible_person_ids(). Using SECURITY DEFINER prevents RLS recursion (42P17)
-- with pipeline_cards, and requiring `sponsor_id in (select public.visible_team_ids())`
-- (without a broad `sponsor_id is null` branch) keeps crossline root leaders isolated.

create or replace function public.can_see_inserted_person(
  p_id text,
  p_workspace_id text,
  p_biz_class text,
  p_owner_id text,
  p_sponsor_id text
) returns boolean
language sql stable security definer set search_path = ''
as $$
  select
    p_workspace_id = public.current_workspace_id()
    and app_private.chat_eligible(public.current_person_id())
    and (
      (
        p_biz_class in ('apprentice', 'ibo')
        and p_sponsor_id in (select public.visible_team_ids())
      )
      or (
        p_biz_class in ('contact', 'prospect', 'customer')
        and (
          coalesce(p_owner_id, p_sponsor_id) = public.current_person_id()
          or (
            coalesce(p_owner_id, p_sponsor_id) in (select public.visible_team_ids())
            and (
              public.upline_contacts_access(coalesce(p_owner_id, p_sponsor_id)) <> 'private'
              or (
                p_biz_class = 'prospect'
                and public.upline_recruiting_access(coalesce(p_owner_id, p_sponsor_id)) <> 'private'
                and exists (
                  select 1
                    from public.pipeline_cards pc
                   where pc.person_id = p_id
                     and pc.workspace_id = p_workspace_id
                     and pc.dropped_at is null
                )
              )
            )
          )
        )
      )
    )
$$;

revoke all on function public.can_see_inserted_person(text, text, text, text, text) from public, anon;
grant execute on function public.can_see_inserted_person(text, text, text, text, text) to authenticated;

drop policy if exists "read visible people" on public.people;
create policy "read visible people" on public.people
  for select to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and (
      id in (select public.visible_person_ids())
      or public.can_see_inserted_person(id, workspace_id, biz_class, owner_id, sponsor_id)
    )
  );

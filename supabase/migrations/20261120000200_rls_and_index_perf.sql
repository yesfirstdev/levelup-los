-- Fork port of upstream 20261120000200_rls_and_index_perf.sql; existing hosted migrations remain unchanged.
-- Phase 3 database performance hardening:
--   1. Index every unindexed foreign key in public (workspace_id RLS filters
--      and cascading delete/set-null FKs).
--   2. Wrap is_candidate() and current_person_id() in (select ...) initPlans
--      on public.milestone_history policies.
--   3. Split cost_overrides' FOR ALL policy into INSERT/UPDATE/DELETE so
--      SELECT queries evaluate only one permissive policy.

-- ---------------------------------------------------------------------------
-- 1. Missing foreign-key and workspace_id indexes
-- ---------------------------------------------------------------------------

create index if not exists activity_workspace_idx on public.activity (workspace_id);
create index if not exists activity_actor_idx on public.activity (actor_id);
create index if not exists agent_connections_workspace_idx on public.agent_connections (workspace_id);
create index if not exists agent_connections_person_idx on public.agent_connections (person_id);
create index if not exists agent_oauth_codes_workspace_idx on public.agent_oauth_codes (workspace_id);
create index if not exists agent_oauth_codes_person_idx on public.agent_oauth_codes (person_id);
create index if not exists agent_pairings_workspace_idx on public.agent_pairings (workspace_id);
create index if not exists agent_pairings_person_idx on public.agent_pairings (person_id);
create index if not exists announcement_drafts_reviewer_idx on public.announcement_drafts (reviewer_id);
create index if not exists attendances_workspace_idx on public.attendances (workspace_id);
create index if not exists attendances_helper_idx on public.attendances (helper_id);
create index if not exists campaigns_workspace_idx on public.campaigns (workspace_id);
create index if not exists card_notes_workspace_idx on public.card_notes (workspace_id);
create index if not exists card_notes_author_idx on public.card_notes (author_id);
create index if not exists card_tasks_created_by_idx on public.card_tasks (created_by);
create index if not exists card_tasks_done_by_idx on public.card_tasks (done_by);
create index if not exists contact_settings_workspace_idx on public.contact_settings (workspace_id);
create index if not exists contacts_workspace_idx on public.contacts (workspace_id);
create index if not exists conversations_created_by_idx on public.conversations (created_by);
create index if not exists conversations_pinned_message_idx on public.conversations (pinned_message_id);
create index if not exists cost_overrides_person_idx on public.cost_overrides (person_id);
create index if not exists customer_moves_moved_by_idx on public.customer_moves (moved_by);
create index if not exists customer_step_hides_workspace_idx on public.customer_step_hides (workspace_id);
create index if not exists dashboard_layouts_workspace_idx on public.dashboard_layouts (workspace_id);
create index if not exists deputies_workspace_idx on public.deputies (workspace_id);
create index if not exists deputies_added_by_idx on public.deputies (added_by);
create index if not exists event_categories_created_by_idx on public.event_categories (created_by);
create index if not exists event_series_category_idx on public.event_series (category_id);
create index if not exists event_series_created_by_idx on public.event_series (created_by);
create index if not exists events_created_by_idx on public.events (created_by);
create index if not exists feature_switches_updated_by_idx on public.feature_switches (updated_by);
create index if not exists feedback_workspace_idx on public.feedback (workspace_id);
create index if not exists feedback_outcome_by_idx on public.feedback (outcome_by);
create index if not exists feedback_replies_author_idx on public.feedback_replies (author_id);
create index if not exists invites_created_by_idx on public.invites (created_by);
create index if not exists invites_sponsor_person_idx on public.invites (sponsor_person_id);
create index if not exists invites_used_by_idx on public.invites (used_by);
create index if not exists learning_workspace_idx on public.learning (workspace_id);
create index if not exists learning_goals_workspace_idx on public.learning_goals (workspace_id);
create index if not exists library_channels_created_by_idx on public.library_channels (created_by);
create index if not exists library_item_speakers_person_idx on public.library_item_speakers (person_id);
create index if not exists library_items_event_idx on public.library_items (event_id);
create index if not exists library_progress_workspace_idx on public.library_progress (workspace_id);
create index if not exists library_topics_created_by_idx on public.library_topics (created_by);
create index if not exists list_entries_added_by_idx on public.list_entries (added_by);
create index if not exists logistics_workspace_idx on public.logistics (workspace_id);
create index if not exists milestone_history_workspace_idx on public.milestone_history (workspace_id);
create index if not exists milestone_history_recorded_by_idx on public.milestone_history (recorded_by);
create index if not exists milestone_marks_workspace_idx on public.milestone_marks (workspace_id);
create index if not exists milestone_marks_marked_by_idx on public.milestone_marks (marked_by);
create index if not exists missed_event_notes_workspace_idx on public.missed_event_notes (workspace_id);
create index if not exists missed_event_notes_by_idx on public.missed_event_notes (by_id);
create index if not exists notifications_actor_idx on public.notifications (actor_id);
create index if not exists notifications_conversation_idx on public.notifications (conversation_id);
create index if not exists notifications_message_idx on public.notifications (message_id);
create index if not exists pipeline_moves_moved_by_idx on public.pipeline_moves (moved_by);
create index if not exists pipeline_step_cancellations_workspace_idx on public.pipeline_step_cancellations (workspace_id);
create index if not exists pipeline_step_cancellations_cancelled_by_idx on public.pipeline_step_cancellations (cancelled_by);
create index if not exists pipeline_step_hides_workspace_idx on public.pipeline_step_hides (workspace_id);
create index if not exists pipeline_team_settings_workspace_idx on public.pipeline_team_settings (workspace_id);
create index if not exists pv_overrides_workspace_idx on public.pv_overrides (workspace_id);
create index if not exists pv_overrides_set_by_idx on public.pv_overrides (set_by);
create index if not exists report_schedules_workspace_idx on public.report_schedules (workspace_id);
create index if not exists reports_reporter_idx on public.reports (reporter_id);
create index if not exists reports_resolved_by_idx on public.reports (resolved_by);
create index if not exists sales_workspace_idx on public.sales (workspace_id);
create index if not exists shared_costs_workspace_idx on public.shared_costs (workspace_id);
create index if not exists shared_costs_owner_idx on public.shared_costs (owner_id);
create index if not exists stage_names_workspace_idx on public.stage_names (workspace_id);
create index if not exists stat_requests_workspace_idx on public.stat_requests (workspace_id);
create index if not exists stat_shares_workspace_idx on public.stat_shares (workspace_id);

-- ---------------------------------------------------------------------------
-- 2. Wrap milestone_history policy helpers in (select ...) initPlans
-- ---------------------------------------------------------------------------

drop policy "the person and their uplines record history" on public.milestone_history;
create policy "the person and their uplines record history" on public.milestone_history
  for insert to authenticated
  with check (
    workspace_id = (select public.current_workspace_id())
    and not (select public.is_candidate())
    and (person_id = (select public.current_person_id()) or public.is_upline_of(person_id))
  );

drop policy "the person and their uplines update history" on public.milestone_history;
create policy "the person and their uplines update history" on public.milestone_history
  for update to authenticated
  using (
    workspace_id = (select public.current_workspace_id())
    and not (select public.is_candidate())
    and (person_id = (select public.current_person_id()) or public.is_upline_of(person_id))
  )
  with check (
    workspace_id = (select public.current_workspace_id())
    and not (select public.is_candidate())
    and (person_id = (select public.current_person_id()) or public.is_upline_of(person_id))
  );

-- ---------------------------------------------------------------------------
-- 3. Remove overlapping FOR ALL policy on cost_overrides for SELECT queries
-- ---------------------------------------------------------------------------

drop policy "organizer sets overrides" on public.cost_overrides;

create policy "organizer inserts overrides" on public.cost_overrides
  for insert to authenticated
  with check (
    app_private.cost_owner(cost_id) = (select public.current_person_id())
    and app_private.cost_workspace(cost_id) = (select public.current_workspace_id())
    and not app_private.has_paid(cost_id, person_id)
  );

create policy "organizer updates overrides" on public.cost_overrides
  for update to authenticated
  using (
    app_private.cost_owner(cost_id) = (select public.current_person_id())
    and not app_private.has_paid(cost_id, person_id)
  )
  with check (
    app_private.cost_owner(cost_id) = (select public.current_person_id())
    and app_private.cost_workspace(cost_id) = (select public.current_workspace_id())
    and not app_private.has_paid(cost_id, person_id)
  );

create policy "organizer deletes overrides" on public.cost_overrides
  for delete to authenticated
  using (
    app_private.cost_owner(cost_id) = (select public.current_person_id())
    and not app_private.has_paid(cost_id, person_id)
  );

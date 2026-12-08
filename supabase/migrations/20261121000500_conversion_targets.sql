-- Customer milestone conversion targets and per-step conversion target overrides
-- on pipeline_team_settings (inherited down the sponsor chain like recruiting targets).

alter table public.pipeline_team_settings
  add column if not exists target_customer_contact_to_meeting integer,
  add column if not exists target_customer_meeting_to_sale integer,
  add column if not exists target_customer_sale_to_ditto integer,
  add column if not exists step_targets jsonb;

alter table public.pipeline_team_settings
  drop constraint if exists pipeline_team_settings_customer_targets_check;

alter table public.pipeline_team_settings
  add constraint pipeline_team_settings_customer_targets_check check (
    (
      target_customer_contact_to_meeting is null
      and target_customer_meeting_to_sale is null
      and target_customer_sale_to_ditto is null
    )
    or (
      target_customer_contact_to_meeting between 1 and 100
      and target_customer_meeting_to_sale between 1 and 100
      and target_customer_sale_to_ditto between 1 and 100
    )
  );

alter table public.pipeline_team_settings
  drop constraint if exists pipeline_team_settings_step_targets_check;

alter table public.pipeline_team_settings
  add constraint pipeline_team_settings_step_targets_check check (
    step_targets is null or jsonb_typeof(step_targets) = 'object'
  );

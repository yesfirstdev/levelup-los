#!/usr/bin/env bash
# Disposable native Supabase only. Never pass a remote URL or link a project.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
if [[ "${CI:-}" != true ]]; then
  echo "Run this fixture in the isolated CI job." >&2
  exit 1
fi
if [[ -e supabase/.temp/project-ref ]]; then
  echo "Refusing to run in a linked checkout." >&2
  exit 1
fi
db=network-marketing-crm
if docker container inspect "supabase_db_$db" >/dev/null 2>&1; then
  echo "A Supabase database container already exists; use a clean disposable runner." >&2
  exit 1
fi
shopt -s nullglob
scratch=$(mktemp -d)
mkdir "$scratch/migrations"
restore_files() {
  for file in "$scratch"/migrations/*.sql; do mv "$file" supabase/migrations/; done
  if [[ -f "$scratch/seed.sql" ]]; then mv "$scratch/seed.sql" supabase/seed.sql; fi
  rm -rf "$scratch"
}
trap restore_files EXIT
for file in supabase/migrations/*.sql; do
  name=${file##*/}
  if [[ "${name%%_*}" > '20261116224042' ]]; then
    mv "$file" "$scratch/migrations/"
  fi
done
baseline_files=(supabase/migrations/*.sql)
[[ ${#baseline_files[@]} -eq 24 ]]
mv supabase/seed.sql "$scratch/seed.sql"
: > supabase/seed.sql
npx supabase start -x studio,imgproxy,mailpit,edge-runtime,logflare,vector
sql() { docker exec -i "supabase_db_$db" psql -U postgres -d postgres -v ON_ERROR_STOP=1 "$@"; }
sql <<'SQL'
do $$
begin
  if (select count(*) from supabase_migrations.schema_migrations) <> 24 then
    raise exception 'Expected the exact 24-migration hosted baseline in disposable Supabase';
  end if;
end $$;
insert into public.workspaces(id,name)
values ('fork-check-west','Synthetic West'),('fork-check-east','Synthetic East');
insert into public.people(id,workspace_id,name,biz_class)
values ('fork-check-lead','fork-check-west','Synthetic West Lead','ibo'),
       ('fork-check-other-lead','fork-check-east','Synthetic East Lead','ibo');
insert into public.people(id,workspace_id,name,biz_class,sponsor_id,referred_by,notes)
values ('fork-check-prospect','fork-check-west','Synthetic Prospect','prospect','fork-check-lead','fork-check-lead','Prospect note');
insert into public.people(id,workspace_id,name,biz_class,owner_id,notes)
values ('fork-check-customer','fork-check-west','Synthetic Customer','customer','fork-check-lead','Customer note'),
       ('fork-check-private','fork-check-east','Synthetic Private','customer','fork-check-other-lead','Private note');
insert into auth.users(id,instance_id,aud,role,email)
values ('99999999-9900-0000-0000-000000000001','00000000-0000-0000-0000-000000000000','authenticated','authenticated','west-upgrade@fixture.test');
insert into public.members(workspace_id,person_id,user_id,role)
values ('fork-check-west','fork-check-lead','99999999-9900-0000-0000-000000000001','leader');
insert into public.events(id,workspace_id,name,category_id,date)
values ('fork-check-event','fork-check-west','Synthetic Event','fork-check-west-conference',current_date);
insert into public.attendances(workspace_id,event_id,person_id,notes,has_ticket)
values ('fork-check-west','fork-check-event','fork-check-prospect','Prospect attendance',true),
       ('fork-check-west','fork-check-event','fork-check-customer','Customer attendance',false);
insert into public.logistics(workspace_id,event_id,person_id,ticket,mode,carpool)
values ('fork-check-west','fork-check-event','fork-check-prospect','bought','fly','solo'),
       ('fork-check-west','fork-check-event','fork-check-customer','planned','drive','van');
insert into public.shared_costs(id,workspace_id,event_id,name,total,owner_id)
values ('fork-check-cost','fork-check-west','fork-check-event','Synthetic Cost',50,'fork-check-lead');
insert into public.shared_cost_members(cost_id,person_id)
values ('fork-check-cost','fork-check-prospect'),('fork-check-cost','fork-check-customer');
insert into public.cost_overrides(cost_id,person_id,amount)
values ('fork-check-cost','fork-check-prospect',15),('fork-check-cost','fork-check-customer',35);
insert into public.payments(cost_id,person_id,ref,amount)
values ('fork-check-cost','fork-check-prospect','Synthetic A',15),
       ('fork-check-cost','fork-check-customer','Synthetic B',35);
insert into public.list_entries(id,workspace_id,owner_id,name,prospect_id,customer_id)
values ('fork-check-legacy-a','fork-check-west','fork-check-lead','Duplicate legacy listing','fork-check-prospect','fork-check-customer'),
       ('fork-check-legacy-b','fork-check-west','fork-check-lead','Competing legacy listing','fork-check-prospect','fork-check-customer');
insert into public.customer_cards(entry_id,workspace_id,column_id)
values ('fork-check-legacy-a','fork-check-west','contact'),
       ('fork-check-legacy-b','fork-check-west','first_meeting');
SQL

# Exercise the exact guarded statement from the candidate on the reconstructed
# baseline. It must roll back before either competing legacy row can disappear.
if sql --single-transaction -f - < "$scratch/migrations/20261121000100_unified_contacts.sql" > "$scratch/guard.log" 2>&1; then
  echo "Unexpectedly accepted conflicting legacy contacts" >&2
  exit 1
fi
grep -F 'LEVELUP_LEGACY_CONTACTS_PRESENT' "$scratch/guard.log"
sql <<'SQL'
do $$
begin
  if (select count(*) from public.list_entries where id like 'fork-check-legacy-%') <> 2
     or (select count(*) from public.customer_cards where entry_id like 'fork-check-legacy-%') <> 2
     or (select count(*) from public.payments where cost_id = 'fork-check-cost') <> 2
     or (select count(*) from public.attendances where event_id = 'fork-check-event') <> 2 then
    raise exception 'The negative rehearsal lost fixture data';
  end if;
end $$;
-- Remove only the explicitly inserted legacy test fixtures to rehearse the
-- empty-source condition; the two pre-existing profiles and both conflicting
-- event/cost rows are deliberately kept.
delete from public.list_entries where id in ('fork-check-legacy-a','fork-check-legacy-b');
SQL

restore_files
trap - EXIT
npx supabase migration up --local
sql <<'SQL'
do $$
begin
  if to_regclass('public.list_entries') is not null
     or to_regclass('public.upline_privacy') is null
     or to_regprocedure('public.customer_person_counts(text[],date,date)') is null
     or to_regprocedure('public.board_columns(text,text)') is not null
     or to_regprocedure('app_private.board_columns(text,text)') is null
     or (select count(*) from public.people where id in ('fork-check-prospect','fork-check-customer') and owner_id = 'fork-check-lead' and sponsor_id = 'fork-check-lead') <> 2
     or not exists(select 1 from public.people where id = 'fork-check-prospect' and referred_by = 'fork-check-lead' and notes = 'Prospect note')
     or not exists(select 1 from public.people where id = 'fork-check-customer' and notes = 'Customer note')
     or (select count(*) from public.payments where cost_id = 'fork-check-cost' and (ref, amount) in (('Synthetic A',15),('Synthetic B',35))) <> 2
     or (select count(*) from public.attendances where event_id = 'fork-check-event' and notes in ('Prospect attendance','Customer attendance')) <> 2
     or (select count(*) from public.logistics where event_id = 'fork-check-event' and mode in ('drive','fly')) <> 2
     or (select count(*) from public.shared_cost_members where cost_id = 'fork-check-cost' and person_id in ('fork-check-prospect','fork-check-customer')) <> 2
     or (select count(*) from public.cost_overrides where cost_id = 'fork-check-cost' and amount in (15,35)) <> 2 then
    raise exception 'Disposable upgrade did not preserve compatible existing records or helper scope';
  end if;
end $$;
begin;
select set_config('request.jwt.claim.sub','99999999-9900-0000-0000-000000000001',true);
set local role authenticated;
do $$
begin
  if not exists(select 1 from public.people where id = 'fork-check-customer')
     or exists(select 1 from public.people where id = 'fork-check-private') then
    raise exception 'Disposable upgrade did not preserve workspace isolation';
  end if;
end $$;
rollback;
SQL

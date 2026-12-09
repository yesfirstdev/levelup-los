-- Preserve the fork's internal lookup scope after importing new migrations.
revoke all on schema app_private from public, anon;
grant usage on schema app_private to authenticated, service_role;
revoke execute on all functions in schema app_private from public, anon;
grant execute on all functions in schema app_private to authenticated, service_role;

-- New SECURITY DEFINER functions must not reopen execution to anon. Keep the
-- narrowly token-scoped invite preview and the separately granted agent role.
do $fork_privacy$
declare f record;
begin
  for f in
    select p.oid::regprocedure as signature
    from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.prosecdef and p.proname <> 'get_invite'
      and not exists (
        select 1 from pg_depend d
        where d.classid = 'pg_proc'::regclass and d.objid = p.oid and d.deptype = 'e'
      )
  loop
    execute format('revoke execute on function %s from public, anon', f.signature);
  end loop;
end
$fork_privacy$;

notify pgrst, 'reload schema';

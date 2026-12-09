-- Phase 3 database performance invariants (migration 20261120000200_rls_and_index_perf):
--   - zero unindexed foreign keys remain in public
--   - cost_overrides has a single SELECT policy (no overlapping FOR ALL)

begin;
select plan(2);

select is(
  (select count(*)::int
     from pg_constraint c
    where c.contype = 'f'
      and c.connamespace = 'public'::regnamespace
      and not exists (
        select 1 from pg_index i
         where i.indrelid = c.conrelid
           and i.indisvalid
           and (i.indkey::smallint[])[0:array_length(c.conkey, 1) - 1] = c.conkey
      )),
  0,
  'every foreign key in public has a matching leading-column index'
);

select is(
  (select count(*)::int
     from pg_policies
    where schemaname = 'public'
      and tablename = 'cost_overrides'
      and cmd in ('SELECT', 'ALL')),
  1,
  'cost_overrides evaluates only one permissive policy on SELECT'
);

select * from finish();
rollback;

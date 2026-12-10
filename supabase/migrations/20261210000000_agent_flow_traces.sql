-- Structural metadata only. The capture process and Studio use a server-side key.
create table public.afs_runs (
    id text primary key,
    name text not null,
    status text not null check (status in ('running', 'completed', 'failed')),
    start_time timestamptz not null,
    end_time timestamptz,
    updated_at timestamptz not null default clock_timestamp(),
    source_path text,
    variant text,
    commit_sha text
);
create index afs_runs_latest on public.afs_runs (start_time desc, id desc);

create table public.afs_spans (
    run_id text not null references public.afs_runs(id) on delete cascade,
    id text not null,
    parent_id text,
    type text not null,
    name text not null,
    start_time timestamptz not null,
    end_time timestamptz not null,
    level text not null,
    primary key (run_id, id)
);

alter table public.afs_runs enable row level security;
alter table public.afs_spans enable row level security;
revoke all on table public.afs_runs, public.afs_spans from public, anon, authenticated, service_role;
grant select, insert on table public.afs_runs, public.afs_spans to service_role;
grant update (status, end_time, updated_at) on public.afs_runs to service_role;

-- A polling reader can see new spans and their run's new version together.
create function public.afs_touch_run_on_spans() returns trigger
language plpgsql set search_path = '' as $$
begin
    update public.afs_runs set updated_at = clock_timestamp()
    where id in (select distinct run_id from inserted_spans);
    return null;
end;
$$;
revoke all on function public.afs_touch_run_on_spans() from public, anon, authenticated;
create trigger afs_touch_run_after_spans
after insert on public.afs_spans
referencing new table as inserted_spans
for each statement execute function public.afs_touch_run_on_spans();

notify pgrst, 'reload schema';

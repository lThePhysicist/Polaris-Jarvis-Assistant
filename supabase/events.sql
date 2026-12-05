-- Phone diagnostics (only you can read them; Jarvis on the PC reads them when you ask it to check logs)
create table if not exists public.events (
  id          bigint generated always as identity primary key,
  user_id     uuid not null default auth.uid() references auth.users on delete cascade,
  device      text not null default 'phone',
  kind        text not null,
  detail      text,
  created_at  timestamptz not null default now()
);
create index if not exists events_recent on public.events (user_id, created_at desc);
alter table public.events enable row level security;
drop policy if exists "own rows" on public.events;
create policy "own rows" on public.events for all to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

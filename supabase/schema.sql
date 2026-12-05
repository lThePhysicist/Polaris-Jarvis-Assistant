-- Jarvis cloud: shared memory between the PC and the phone.
-- Run once in Supabase: Dashboard -> SQL Editor -> New query -> paste -> Run.
-- Row Level Security: every row belongs to one user; nobody else (not even with the public key) can read it.

create table if not exists public.reminders (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null default auth.uid() references auth.users on delete cascade,
  text        text not null,
  due_at      timestamptz,
  done        boolean not null default false,
  source      text not null default 'pc',          -- pc | phone
  created_at  timestamptz not null default now()
);

create table if not exists public.notes (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null default auth.uid() references auth.users on delete cascade,
  text        text not null,
  source      text not null default 'pc',
  created_at  timestamptz not null default now()
);

-- Commands sent from one device to the other ("pause the music on my PC")
create table if not exists public.commands (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null default auth.uid() references auth.users on delete cascade,
  target      text not null check (target in ('pc', 'phone')),
  text        text not null,
  status      text not null default 'pending' check (status in ('pending', 'done', 'failed')),
  result      text,
  created_at  timestamptz not null default now(),
  done_at     timestamptz
);

create index if not exists reminders_due on public.reminders (user_id, done, due_at);
create index if not exists commands_pending on public.commands (user_id, target, status, created_at);

alter table public.reminders enable row level security;
alter table public.notes     enable row level security;
alter table public.commands  enable row level security;

do $$
declare t text;
begin
  foreach t in array array['reminders', 'notes', 'commands'] loop
    execute format('drop policy if exists "own rows" on public.%I', t);
    execute format('create policy "own rows" on public.%I for all to authenticated
                    using (user_id = auth.uid()) with check (user_id = auth.uid())', t);
  end loop;
end $$;

-- Live updates: the PC hears phone commands instantly (and the other way round)
do $$
begin
  begin
    alter publication supabase_realtime add table public.commands, public.reminders;
  exception when duplicate_object then null;
  end;
end $$;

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

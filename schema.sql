-- HelpDesk+ database setup. Safe to run more than once.

-- 1) Unique usernames (skipped if it already exists)
do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'users_username_key'
      and conrelid = 'public.users'::regclass
  ) then
    alter table public.users add constraint users_username_key unique (username);
  end if;
end $$;

-- Usernames are compared case-insensitively ("Juan" and "juan" are the same person).
-- If you already have two usernames that differ only by capitals, this is skipped.
do $$
begin
  create unique index if not exists users_username_lower_key
    on public.users (lower(username));
exception when others then
  raise notice 'Skipped case-insensitive username index: %', sqlerrm;
end $$;

-- 2) Account workflow columns
alter table public.users add column if not exists user_type  text;          -- STUDENT / FACULTY / STAFF / IT_STAFF
alter table public.users add column if not exists created_at timestamptz default now();
alter table public.users add column if not exists status     text;          -- PENDING / ACTIVE / REJECTED / DISABLED

alter table public.users add column if not exists id_number  text;          -- student number or employee ID
alter table public.users add column if not exists department text;          -- program (students) / college, office or unit
alter table public.users add column if not exists year_level text;          -- students only
create unique index if not exists users_id_number_key
  on public.users (id_number) where id_number is not null;

-- Existing accounts (including your admin) stay able to log in:
update public.users set status = 'ACTIVE' where status is null;
update public.users set status = 'ACTIVE' where upper(role) = 'ADMIN';

-- New registrations start as PENDING until the admin approves them:
alter table public.users alter column status set default 'PENDING';
alter table public.users alter column status set not null;

alter table public.users drop constraint if exists users_status_check;
alter table public.users add constraint users_status_check
  check (status in ('PENDING', 'ACTIVE', 'REJECTED', 'DISABLED'));

-- 3) Security questions (password recovery). Answers are stored hashed.
create table if not exists public.security_answers (
  user_id        uuid primary key references auth.users(id) on delete cascade,
  question_1     text not null,
  answer_1_hash  text not null,
  question_2     text not null,
  answer_2_hash  text not null,
  question_3     text not null,
  answer_3_hash  text not null,
  created_at     timestamptz not null default now()
);
alter table public.security_answers enable row level security;  -- no policies: server only

-- 4) Password history (hashed). Used to stop people reusing recent passwords
--    and to keep an audit trail of password changes. NEVER stores plain text.
--    (Your real login password is already hashed by Supabase Auth in auth.users.)
create table if not exists public.password_history (
  id            bigint generated always as identity primary key,
  user_id       uuid not null references auth.users(id) on delete cascade,
  password_hash text not null,
  changed_via   text not null,   -- registration | email_link | security_questions | admin_created
  changed_at    timestamptz not null default now()
);
create index if not exists password_history_user_idx
  on public.password_history (user_id, changed_at desc);

-- 5) One-time reset links sent by email. Only a SHA-256 hash of the token is stored.
create table if not exists public.password_reset_tokens (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null references auth.users(id) on delete cascade,
  token_hash  text not null unique,
  created_at  timestamptz not null default now(),
  expires_at  timestamptz not null,
  used_at     timestamptz
);
create index if not exists password_reset_tokens_user_idx
  on public.password_reset_tokens (user_id, created_at desc);

-- Lock the sensitive tables: RLS on with no policies, and no API access for
-- the anon / authenticated roles. Only your Flask server (service role) can use them.
alter table public.password_history       enable row level security;
alter table public.password_reset_tokens  enable row level security;
revoke all on public.password_history       from anon, authenticated;
revoke all on public.password_reset_tokens  from anon, authenticated;
revoke all on public.security_answers       from anon, authenticated;

-- OPTIONAL: if creating an IT Staff account fails, your "role" column may have a
-- check constraint. See what values it allows with:
--   select conname, pg_get_constraintdef(oid)
--   from pg_constraint where conrelid = 'public.users'::regclass;

-- =====================================================================
--  HelpDesk+  |  Marikina Polytechnic College
--  Database setup / upgrade for Supabase (PostgreSQL)
--
--  * Safe to run more than once. It never deletes your data.
--  * Run the WHOLE file in:  Supabase > SQL Editor > New query > Run
--  * Everything your program already does is kept; this adds the tables,
--    columns, rules and indexes needed for tickets, reports and security.
-- =====================================================================


-- ---------------------------------------------------------------------
-- 0. Helper functions
-- ---------------------------------------------------------------------
create or replace function public.set_updated_at()
returns trigger language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end $$;


-- ---------------------------------------------------------------------
-- 1. users  (accounts + profile)
-- ---------------------------------------------------------------------
alter table public.users add column if not exists user_type      text;       -- STUDENT / FACULTY / STAFF / IT_STAFF
alter table public.users add column if not exists id_number      text;       -- student number or employee ID
alter table public.users add column if not exists department     text;       -- program, college, office or unit
alter table public.users add column if not exists year_level     text;       -- students only
alter table public.users add column if not exists first_name     text;
alter table public.users add column if not exists middle_initial text;
alter table public.users add column if not exists surname        text;
alter table public.users add column if not exists phone          text;
alter table public.users add column if not exists approved_by    uuid references public.users(user_id) on delete set null;
alter table public.users add column if not exists approved_at    timestamptz;
alter table public.users add column if not exists last_login_at  timestamptz;
alter table public.users add column if not exists updated_at     timestamptz not null default now();

alter table public.users drop constraint if exists users_user_type_check;
alter table public.users add constraint users_user_type_check
  check (user_type is null or user_type in ('STUDENT', 'FACULTY', 'STAFF', 'IT_STAFF')) not valid;

create index if not exists users_status_idx  on public.users (status);
create index if not exists users_role_idx    on public.users (role);
create index if not exists users_created_idx on public.users (created_at desc);

-- A student number / employee ID can only belong to one account.
create unique index if not exists users_id_number_key
  on public.users (id_number) where id_number is not null;

-- "Juan" and "juan" are the same username / email. Skipped (with a notice)
-- if existing rows already clash.
do $$
begin
  create unique index if not exists users_username_lower_key on public.users (lower(username));
  create unique index if not exists users_email_lower_key    on public.users (lower(email));
exception when others then
  raise notice 'Skipped case-insensitive unique indexes: %', sqlerrm;
end $$;

drop trigger if exists trg_users_updated_at on public.users;
create trigger trg_users_updated_at before update on public.users
  for each row execute function public.set_updated_at();


-- ---------------------------------------------------------------------
-- 2. categories
-- ---------------------------------------------------------------------
alter table public.categories add column if not exists is_active  boolean not null default true;
alter table public.categories add column if not exists updated_at timestamptz not null default now();

drop trigger if exists trg_categories_updated_at on public.categories;
create trigger trg_categories_updated_at before update on public.categories
  for each row execute function public.set_updated_at();

insert into public.categories (category_name, description) values
  ('Hardware',            'Computer and hardware-related problems'),
  ('Software',            'Application and software-related problems'),
  ('Network/Internet',    'Network and internet connectivity problems'),
  ('Printer',             'Printer and printing-related problems'),
  ('Account/Access',      'Login, account, and system access problems'),
  ('Other IT Concerns',   'Other IT-related technical concerns')
on conflict (category_name) do nothing;


-- ---------------------------------------------------------------------
-- 3. tickets
-- ---------------------------------------------------------------------
alter table public.tickets add column if not exists due_at            timestamptz;   -- SLA target
alter table public.tickets add column if not exists first_response_at timestamptz;
alter table public.tickets add column if not exists closed_at         timestamptz;
alter table public.tickets add column if not exists resolution_notes  text;
alter table public.tickets add column if not exists rating            smallint;      -- 1-5, given by the requester
alter table public.tickets add column if not exists feedback          text;
alter table public.tickets add column if not exists rated_at          timestamptz;

alter table public.tickets drop constraint if exists tickets_rating_check;
alter table public.tickets add constraint tickets_rating_check
  check (rating is null or rating between 1 and 5);
alter table public.tickets drop constraint if exists tickets_title_len_check;
alter table public.tickets add constraint tickets_title_len_check
  check (char_length(title) between 5 and 120) not valid;
alter table public.tickets drop constraint if exists tickets_description_len_check;
alter table public.tickets add constraint tickets_description_len_check
  check (char_length(description) between 10 and 4000) not valid;

-- Friendly sequential ticket numbers: HD-2026-00001, HD-2026-00002 ...
create sequence if not exists public.ticket_number_seq;

create or replace function public.next_ticket_number()
returns text language sql as $$
  select 'HD-' || to_char(now() at time zone 'Asia/Manila', 'YYYY') || '-'
         || lpad(nextval('public.ticket_number_seq')::text, 5, '0')
$$;

alter table public.tickets alter column ticket_number set default public.next_ticket_number();

-- Only IT staff / admins can be assigned a ticket.
create or replace function public.assert_assignable(staff uuid)
returns void language plpgsql as $$
begin
  if staff is not null and not exists (
    select 1 from public.users u where u.user_id = staff and u.role in ('STAFF', 'ADMIN')
  ) then
    raise exception 'Tickets can only be assigned to IT staff or administrators';
  end if;
end $$;

-- Keeps updated_at / resolved_at / closed_at correct no matter who edits a ticket.
create or replace function public.tickets_before_write()
returns trigger language plpgsql as $$
begin
  if tg_op = 'UPDATE' then
    new.updated_at := now();
    if new.assigned_staff_id is distinct from old.assigned_staff_id then
      perform public.assert_assignable(new.assigned_staff_id);
    end if;
    if new.status = 'RESOLVED' and old.status is distinct from 'RESOLVED' then
      new.resolved_at := now();
    end if;
  else
    perform public.assert_assignable(new.assigned_staff_id);
  end if;

  if new.status = 'CLOSED' then
    new.closed_at   := coalesce(new.closed_at, now());
    new.resolved_at := coalesce(new.resolved_at, now());
  elsif new.status = 'RESOLVED' then
    new.closed_at := null;
  else                                   -- OPEN / ASSIGNED / IN PROGRESS (also when re-opened)
    new.resolved_at := null;
    new.closed_at   := null;
  end if;
  return new;
end $$;

drop trigger if exists trg_tickets_write on public.tickets;
create trigger trg_tickets_write before insert or update on public.tickets
  for each row execute function public.tickets_before_write();

create index if not exists tickets_requester_idx on public.tickets (requester_id, created_at desc);
create index if not exists tickets_assigned_idx  on public.tickets (assigned_staff_id, status);
create index if not exists tickets_status_idx    on public.tickets (status, created_at desc);
create index if not exists tickets_category_idx  on public.tickets (category_id);
create index if not exists tickets_due_idx       on public.tickets (due_at)
  where status in ('OPEN', 'ASSIGNED', 'IN PROGRESS');


-- ---------------------------------------------------------------------
-- 4. ticket_history  (who did what, and when)
-- ---------------------------------------------------------------------
alter table public.ticket_history add column if not exists action text not null default 'STATUS_CHANGE';
create index if not exists ticket_history_ticket_idx on public.ticket_history (ticket_id, updated_at);


-- ---------------------------------------------------------------------
-- 5. ticket_comments  (conversation + internal technician notes)
-- ---------------------------------------------------------------------
create table if not exists public.ticket_comments (
  comment_id   bigint generated always as identity primary key,
  ticket_id    bigint not null references public.tickets(ticket_id) on delete cascade,
  author_id    uuid   not null references public.users(user_id),
  body         text   not null check (char_length(body) between 1 and 2000),
  is_internal  boolean not null default false,      -- true = visible to IT staff/admin only
  created_at   timestamptz not null default now()
);
create index if not exists ticket_comments_ticket_idx on public.ticket_comments (ticket_id, created_at);


-- ---------------------------------------------------------------------
-- 6. notifications  (in-app bell)
-- ---------------------------------------------------------------------
create table if not exists public.notifications (
  notification_id bigint generated always as identity primary key,
  user_id     uuid not null references public.users(user_id) on delete cascade,
  ticket_id   bigint references public.tickets(ticket_id) on delete cascade,
  title       text not null,
  message     text not null,
  read_at     timestamptz,
  created_at  timestamptz not null default now()
);
create index if not exists notifications_user_idx on public.notifications (user_id, read_at, created_at desc);


-- ---------------------------------------------------------------------
-- 7. audit_logs  (administrator / security activity)
-- ---------------------------------------------------------------------
create table if not exists public.audit_logs (
  log_id     bigint generated always as identity primary key,
  actor_id   uuid references public.users(user_id) on delete set null,
  action     text not null,
  entity     text not null,
  entity_id  text,
  details    jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);
create index if not exists audit_logs_created_idx on public.audit_logs (created_at desc);
create index if not exists audit_logs_actor_idx   on public.audit_logs (actor_id);


-- ---------------------------------------------------------------------
-- 8. system_settings  (editable by the admin)
-- ---------------------------------------------------------------------
create table if not exists public.system_settings (
  setting_key   text primary key,
  setting_value text not null,
  description   text,
  updated_by    uuid references public.users(user_id) on delete set null,
  updated_at    timestamptz not null default now()
);

insert into public.system_settings (setting_key, setting_value, description) values
  ('registration_open',   'true',               'Allow new people to register'),
  ('email_notifications', 'true',               'Send ticket and account emails'),
  ('sla_hours_urgent',    '4',                  'Target hours to resolve URGENT tickets'),
  ('sla_hours_high',      '24',                 'Target hours to resolve HIGH tickets'),
  ('sla_hours_normal',    '72',                 'Target hours to resolve NORMAL tickets'),
  ('sla_hours_low',       '120',                'Target hours to resolve LOW tickets'),
  ('support_contact',     'IT Support Office',  'Shown to users as where to get help')
on conflict (setting_key) do nothing;


-- ---------------------------------------------------------------------
-- 9. Passwords: hashed history, security answers, email reset links
-- ---------------------------------------------------------------------
-- (Your real login password is hashed by Supabase Auth in auth.users.
--  public.password_history is an extra HASHED record used to block re-using
--  recent passwords and to keep an audit trail. No plain text is ever stored.)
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

create table if not exists public.password_history (
  id            bigint generated always as identity primary key,
  user_id       uuid not null references auth.users(id) on delete cascade,
  password_hash text not null,
  changed_via   text not null,
  changed_at    timestamptz not null default now()
);
alter table public.password_history drop constraint if exists password_history_via_check;
alter table public.password_history add constraint password_history_via_check
  check (changed_via in ('registration', 'email_link', 'security_questions', 'admin_created', 'account_settings')) not valid;
create index if not exists password_history_user_idx on public.password_history (user_id, changed_at desc);

create table if not exists public.password_reset_tokens (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null references auth.users(id) on delete cascade,
  token_hash  text not null unique,                 -- only a SHA-256 hash is stored
  created_at  timestamptz not null default now(),
  expires_at  timestamptz not null,
  used_at     timestamptz
);
alter table public.password_reset_tokens add column if not exists purpose text not null default 'RESET';
alter table public.password_reset_tokens drop constraint if exists password_reset_tokens_purpose_check;
alter table public.password_reset_tokens add constraint password_reset_tokens_purpose_check
  check (purpose in ('RESET', 'CHANGE'));            -- RESET = forgot password, CHANGE = change in settings
create index if not exists password_reset_tokens_user_idx on public.password_reset_tokens (user_id, created_at desc);


-- ---------------------------------------------------------------------
-- 10. ticket_details view  (one fast query for every ticket list/page)
-- ---------------------------------------------------------------------
drop view if exists public.ticket_details;
create view public.ticket_details as
select
  t.ticket_id, t.ticket_number, t.title, t.description, t.location,
  t.priority, t.status,
  t.created_at, t.updated_at, t.due_at, t.first_response_at,
  t.resolved_at, t.closed_at, t.resolution_notes,
  t.rating, t.feedback, t.rated_at,
  t.requester_id,
  r.full_name   as requester_name,
  r.username    as requester_username,
  r.email       as requester_email,
  r.user_type   as requester_type,
  r.department  as requester_department,
  t.assigned_staff_id,
  s.full_name   as staff_name,
  s.username    as staff_username,
  t.category_id,
  c.category_name,
  (t.due_at is not null
     and t.due_at < now()
     and t.status in ('OPEN', 'ASSIGNED', 'IN PROGRESS')) as is_overdue
from public.tickets t
join public.users r      on r.user_id = t.requester_id
join public.categories c on c.category_id = t.category_id
left join public.users s on s.user_id = t.assigned_staff_id;


-- ---------------------------------------------------------------------
-- 11. Security: only the Flask server (service role) may touch these tables
-- ---------------------------------------------------------------------
alter table public.categories            enable row level security;
alter table public.tickets               enable row level security;
alter table public.ticket_history        enable row level security;
alter table public.ticket_comments       enable row level security;
alter table public.notifications         enable row level security;
alter table public.audit_logs            enable row level security;
alter table public.system_settings       enable row level security;
alter table public.security_answers      enable row level security;
alter table public.password_history      enable row level security;
alter table public.password_reset_tokens enable row level security;

revoke all on public.categories, public.tickets, public.ticket_history,
              public.ticket_comments, public.notifications, public.audit_logs,
              public.system_settings, public.security_answers,
              public.password_history, public.password_reset_tokens,
              public.ticket_details
  from anon, authenticated;

grant all on all tables    in schema public to service_role;
grant all on all sequences in schema public to service_role;


-- ---------------------------------------------------------------------
-- OPTIONAL hardening for public.users (read this first)
-- ---------------------------------------------------------------------
-- Your Flask server reads/writes `users` with the service role, so the public
-- "anon" key does not need any access to it. To lock it down, run:
--
--   alter table public.users enable row level security;
--   revoke all on public.users from anon, authenticated;
--
-- Do this only if the trigger that creates a profile after sign-up is declared
-- "security definer" (the Supabase default template is). Then test a new
-- registration. If registration breaks, undo with:
--   grant select, insert, update on public.users to anon, authenticated;
--   alter table public.users disable row level security;

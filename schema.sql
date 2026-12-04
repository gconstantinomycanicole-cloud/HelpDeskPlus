-- =====================================================================
--  HelpDesk+  |  Marikina Polytechnic College
--  Database setup for Supabase (PostgreSQL): builds the whole database on a new
--  project, and upgrades an existing one.
--
--  * Safe to run more than once. It never deletes your data (the only exception:
--    it removes the retired mobile-number column, which the system no longer collects).
--  * Run the WHOLE file in:  Supabase > SQL Editor > New query > Run
--  * If the app shows "Internal Server Error", run this file again, then
--    open  Admin > System Health  to see what is still missing.
-- =====================================================================


-- ---------------------------------------------------------------------
-- A. Core tables (only created when missing, so an existing database is left alone;
--    later sections add the remaining columns, rules, indexes and triggers)
-- ---------------------------------------------------------------------
create table if not exists public.users (
  user_id     uuid primary key references auth.users(id) on delete cascade,
  full_name   text not null,
  username    text not null,
  email       text not null,
  role        text not null default 'REQUESTER' check (role in ('REQUESTER', 'STAFF', 'ADMIN')),
  status      text not null default 'PENDING',
  created_at  timestamptz not null default now()
);

create table if not exists public.categories (
  category_id    bigint generated always as identity primary key,
  category_name  text not null unique,
  description    text,
  created_at     timestamptz not null default now()
);

create table if not exists public.tickets (
  ticket_id            bigint generated always as identity primary key,
  ticket_number        text not null unique,          -- default is set in section 4
  requester_id         uuid   not null references public.users(user_id),
  category_id          bigint not null references public.categories(category_id),
  assigned_staff_id    uuid references public.users(user_id) on delete set null,
  title                text not null,
  description          text not null,
  location             text,
  priority             text not null default 'NORMAL' check (priority in ('LOW', 'NORMAL', 'HIGH', 'URGENT')),
  status               text not null default 'OPEN',
  created_at           timestamptz not null default now(),
  updated_at           timestamptz not null default now(),
  resolved_at          timestamptz,
  resolution_summary   text,
  requester_updated_at timestamptz
);

create table if not exists public.ticket_history (
  history_id        bigint generated always as identity primary key,
  ticket_id         bigint not null references public.tickets(ticket_id) on delete cascade,
  updated_by        uuid references public.users(user_id) on delete set null,
  previous_status   text,
  new_status        text,
  notes             text,
  updated_at        timestamptz not null default now(),
  action_type       text not null default 'STATUS_CHANGE',
  previous_priority text,
  new_priority      text,
  previous_assignee uuid,
  new_assignee      uuid,
  metadata          jsonb not null default '{}'::jsonb
);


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
-- 1. users
-- ---------------------------------------------------------------------
alter table public.users add column if not exists user_type      text;       -- STUDENT / FACULTY / STAFF / ICT_STAFF
alter table public.users add column if not exists id_number      text;       -- student number or employee ID
alter table public.users add column if not exists last_seen_at   timestamptz; -- "online now" (updated while the site is open)
alter table public.users add column if not exists department     text;
alter table public.users add column if not exists year_level     text;
alter table public.users add column if not exists first_name     text;
-- Preserve existing initials when upgrading an older deployment.
do $$
begin
  if exists (select 1 from information_schema.columns where table_schema = 'public'
             and table_name = 'users' and column_name = 'middle_initial') then
    if exists (select 1 from information_schema.columns where table_schema = 'public'
               and table_name = 'users' and column_name = 'middle_name') then
      update public.users set middle_name = middle_initial
        where middle_name is null and middle_initial is not null;
      alter table public.users drop column middle_initial;
    else
      alter table public.users rename column middle_initial to middle_name;
    end if;
  end if;
end $$;
alter table public.users add column if not exists middle_name text;
alter table public.users add column if not exists email_confirmed_at timestamptz;
alter table public.users add column if not exists admin_notified_at timestamptz;
alter table public.users add column if not exists surname        text;
alter table public.users drop column if exists phone;
alter table public.users add column if not exists approved_by    uuid references public.users(user_id) on delete set null;
alter table public.users add column if not exists approved_at    timestamptz;
alter table public.users add column if not exists last_login_at  timestamptz;
alter table public.users add column if not exists is_available   boolean not null default true;   -- ICT staff: on duty?
alter table public.users add column if not exists consent_at     timestamptz;                      -- accepted the privacy notice
alter table public.users add column if not exists deleted_at     timestamptz;
alter table public.users add column if not exists updated_at     timestamptz not null default now();

alter table public.users add column if not exists deleted_via text check (deleted_via in ('OWNER', 'ADMIN'));
alter table public.users add column if not exists previous_status text;
alter table public.users add column if not exists session_version uuid not null default gen_random_uuid();
update public.users set status = 'DELETED' where status <> 'DELETED' and
  (deleted_at is not null or lower(email) like '%@deleted.invalid');

create table if not exists public.login_sessions (
    id uuid primary key,
    user_id uuid not null references auth.users(id) on delete cascade,
    expires_at timestamptz not null,
    page_id uuid,
    closing_at timestamptz
);
create index if not exists login_sessions_user_idx on public.login_sessions (user_id);
create index if not exists login_sessions_expiry_idx on public.login_sessions (expires_at);
alter table public.login_sessions enable row level security;
revoke all on public.login_sessions from public, anon, authenticated;
grant select, insert, update, delete on public.login_sessions to service_role;
create unique index if not exists users_id_number_upper_key on public.users (upper(id_number)) where id_number is not null;

-- status may now also be DELETED (account removed by its owner, personal data erased)
do $$
declare c record;
begin
  for c in select conname from pg_constraint
           where conrelid = 'public.users'::regclass and contype = 'c'
             and pg_get_constraintdef(oid) ilike '%''PENDING''%'
  loop
    execute format('alter table public.users drop constraint %I', c.conname);
  end loop;
  alter table public.users add constraint users_status_check
    check (status in ('PENDING', 'ACTIVE', 'REJECTED', 'DISABLED', 'DELETED'));
end $$;

alter table public.users drop constraint if exists users_user_type_check;
update public.users set user_type = 'ICT_STAFF' where user_type = 'IT_STAFF';
alter table public.users add constraint users_user_type_check
  check (user_type is null or user_type in ('STUDENT', 'FACULTY', 'STAFF', 'ICT_STAFF')) not valid;

create index if not exists users_status_idx  on public.users (status);
create index if not exists users_role_idx    on public.users (role);
create index if not exists users_created_idx on public.users (created_at desc);
create unique index if not exists users_id_number_key
  on public.users (id_number) where id_number is not null;

do $$
begin
  create unique index if not exists users_username_key on public.users (username);
  drop index if exists public.users_username_lower_key;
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
-- 3. assets  (campus equipment, each with a QR label)
-- ---------------------------------------------------------------------
create table if not exists public.assets (
  asset_id    bigint generated always as identity primary key,
  asset_tag   text not null unique,                       -- e.g. PC-LAB1-05 (printed on the QR label)
  name        text not null,
  asset_type  text not null default 'Other',
  location    text,                                       -- building / room
  status      text not null default 'ACTIVE' check (status in ('ACTIVE', 'IN_REPAIR', 'RETIRED')),
  notes       text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);
create index if not exists assets_location_idx on public.assets (location);
drop trigger if exists trg_assets_updated_at on public.assets;
create trigger trg_assets_updated_at before update on public.assets
  for each row execute function public.set_updated_at();


-- ---------------------------------------------------------------------
-- 4. tickets
-- ---------------------------------------------------------------------
alter table public.tickets add column if not exists due_at            timestamptz;   -- resolve-by target
alter table public.tickets add column if not exists response_due_at   timestamptz;   -- first-response target
alter table public.tickets add column if not exists first_response_at timestamptz;
alter table public.tickets add column if not exists closed_at         timestamptz;
alter table public.tickets add column if not exists resolution_notes  text;
alter table public.tickets add column if not exists rating            smallint;
alter table public.tickets add column if not exists feedback          text;
alter table public.tickets add column if not exists rated_at          timestamptz;
alter table public.tickets add column if not exists asset_id          bigint references public.assets(asset_id) on delete set null;
alter table public.tickets add column if not exists source            text not null default 'WEB';
alter table public.tickets add column if not exists created_by        uuid references public.users(user_id) on delete set null;

alter table public.tickets drop constraint if exists tickets_source_check;
alter table public.tickets add constraint tickets_source_check
  check (source in ('WEB', 'WALK_IN', 'PHONE', 'OTHER'));

-- status may now also be ON HOLD (waiting for the requester)
do $$
declare c record;
begin
  for c in select conname from pg_constraint
           where conrelid = 'public.tickets'::regclass and contype = 'c'
             and pg_get_constraintdef(oid) ilike '%''OPEN''%'
  loop
    execute format('alter table public.tickets drop constraint %I', c.conname);
  end loop;
  alter table public.tickets add constraint tickets_status_check
    check (status in ('OPEN', 'ASSIGNED', 'IN PROGRESS', 'ON HOLD', 'RESOLVED', 'CLOSED'));
end $$;

alter table public.tickets drop constraint if exists tickets_rating_check;
alter table public.tickets add constraint tickets_rating_check
  check (rating is null or rating between 1 and 5);
alter table public.tickets drop constraint if exists tickets_title_len_check;
alter table public.tickets add constraint tickets_title_len_check
  check (char_length(title) between 5 and 120) not valid;
alter table public.tickets drop constraint if exists tickets_description_len_check;
alter table public.tickets add constraint tickets_description_len_check
  check (char_length(description) between 10 and 4000) not valid;

-- Sequential ticket numbers: HD-2026-00001, HD-2026-00002 ...
create sequence if not exists public.ticket_number_seq;
create or replace function public.next_ticket_number()
returns text language sql as $$
  select 'HD-' || to_char(now() at time zone 'Asia/Manila', 'YYYY') || '-'
         || lpad(nextval('public.ticket_number_seq')::text, 5, '0')
$$;
alter table public.tickets alter column ticket_number set default public.next_ticket_number();

create or replace function public.assert_assignable(staff uuid)
returns void language plpgsql as $$
begin
  if staff is not null and not exists (
    select 1 from public.users u where u.user_id = staff and u.role in ('STAFF', 'ADMIN')
  ) then
    raise exception 'Tickets can only be assigned to ICT staff or administrators';
  end if;
end $$;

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
  else                                   -- OPEN / ASSIGNED / IN PROGRESS / ON HOLD (also when re-opened)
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
create index if not exists tickets_asset_idx     on public.tickets (asset_id);
create index if not exists tickets_due_idx       on public.tickets (due_at)
  where status in ('OPEN', 'ASSIGNED', 'IN PROGRESS');


-- ---------------------------------------------------------------------
-- 5. ticket_history  (who did what, when. updated_by empty = the system)
-- ---------------------------------------------------------------------
alter table public.ticket_history add column if not exists action text not null default 'STATUS_CHANGE';
alter table public.ticket_history alter column updated_by drop not null;
create index if not exists ticket_history_ticket_idx on public.ticket_history (ticket_id, updated_at);


-- ---------------------------------------------------------------------
-- 6. Conversation, notifications, audit log, settings
-- ---------------------------------------------------------------------
create table if not exists public.ticket_comments (
  comment_id   bigint generated always as identity primary key,
  ticket_id    bigint not null references public.tickets(ticket_id) on delete cascade,
  author_id    uuid   not null references public.users(user_id),
  body         text   not null check (char_length(body) between 1 and 2000),
  is_internal  boolean not null default false,
  created_at   timestamptz not null default now()
);
create index if not exists ticket_comments_ticket_idx on public.ticket_comments (ticket_id, created_at);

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

create table if not exists public.system_settings (
  setting_key   text primary key,
  setting_value text not null,
  description   text,
  updated_by    uuid references public.users(user_id) on delete set null,
  updated_at    timestamptz not null default now()
);
insert into public.system_settings (setting_key, setting_value, description) values
  ('registration_open',      'true',               'Allow new people to register'),
  ('email_ticket_updates',   'true',               'Email requesters about their tickets'),
  ('email_account_updates',  'true',               'Email people when their account is approved or rejected'),
  ('auto_assign',            'true',               'Automatically give new tickets to the best available technician'),
  ('outage_threshold',       '3',                  'Reports about the same place and problem that trigger an outage alert'),
  ('sla_hours_urgent',       '4',                  'Resolve within (hours): urgent'),
  ('sla_hours_high',         '24',                 'Resolve within (hours): high'),
  ('sla_hours_normal',       '72',                 'Resolve within (hours): normal'),
  ('sla_hours_low',          '120',                'Resolve within (hours): low'),
  ('response_hours_urgent',  '1',                  'First response within (hours): urgent'),
  ('response_hours_high',    '4',                  'First response within (hours): high'),
  ('response_hours_normal',  '8',                  'First response within (hours): normal'),
  ('response_hours_low',     '24',                 'First response within (hours): low'),
  ('timezone',               'Asia/Manila',        'Time zone used to show dates and build reports'),
  ('support_contact',        'IT Support Office',  'Shown to users as where to get help')
on conflict (setting_key) do nothing;


-- ---------------------------------------------------------------------
-- 7. Smart assignment, help center, announcements
-- ---------------------------------------------------------------------
create table if not exists public.staff_skills (          -- which categories each technician handles
  staff_id    uuid   not null references public.users(user_id) on delete cascade,
  category_id bigint not null references public.categories(category_id) on delete cascade,
  primary key (staff_id, category_id)
);

create table if not exists public.kb_articles (            -- self-help articles
  article_id   bigint generated always as identity primary key,
  title        text not null check (char_length(title) between 5 and 150),
  body         text not null check (char_length(body) between 10 and 8000),
  category_id  bigint references public.categories(category_id) on delete set null,
  is_published boolean not null default true,
  views        integer not null default 0,
  helpful_yes  integer not null default 0,
  helpful_no   integer not null default 0,
  created_by   uuid references public.users(user_id) on delete set null,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now()
);
create index if not exists kb_articles_category_idx on public.kb_articles (category_id);
drop trigger if exists trg_kb_articles_updated_at on public.kb_articles;
create trigger trg_kb_articles_updated_at before update on public.kb_articles
  for each row execute function public.set_updated_at();

create table if not exists public.kb_votes (               -- one vote per person per article
  article_id bigint not null references public.kb_articles(article_id) on delete cascade,
  user_id    uuid   not null references public.users(user_id) on delete cascade,
  helpful    boolean not null,
  created_at timestamptz not null default now(),
  primary key (article_id, user_id)
);

create table if not exists public.announcements (          -- campus-wide notices and outage banners
  announcement_id bigint generated always as identity primary key,
  title      text not null check (char_length(title) between 3 and 120),
  message    text not null check (char_length(message) between 3 and 1000),
  severity   text not null default 'INFO' check (severity in ('INFO', 'WARNING', 'OUTAGE')),
  starts_at  timestamptz not null default now(),
  ends_at    timestamptz,
  is_active  boolean not null default true,
  created_by uuid references public.users(user_id) on delete set null,
  created_at timestamptz not null default now()
);

create table if not exists public.office_closures (         -- holidays / days the IT office is closed
  closure_date date primary key,
  reason     text not null default '' check (char_length(reason) <= 80),
  created_by uuid references public.users(user_id) on delete set null,
  created_at timestamptz not null default now()
);

alter table public.tickets add column if not exists after_hours boolean not null default false;  -- received while the office was closed


-- ---------------------------------------------------------------------
-- 8. Passwords: hashed history, email codes and administrator reset links
-- ---------------------------------------------------------------------
drop table if exists public.security_answers;

create table if not exists public.password_history (
  id            bigint generated always as identity primary key,
  user_id       uuid not null references auth.users(id) on delete cascade,
  password_hash text not null,
  changed_via   text not null,
  changed_at    timestamptz not null default now()
);
alter table public.password_history drop constraint if exists password_history_via_check;
alter table public.password_history add constraint password_history_via_check
  check (changed_via in ('registration', 'email_link', 'security_questions', 'email_otp', 'admin_created', 'account_settings')) not valid;
create index if not exists password_history_user_idx on public.password_history (user_id, changed_at desc);

create table if not exists public.password_reset_tokens (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null references auth.users(id) on delete cascade,
  token_hash  text not null unique,
  created_at  timestamptz not null default now(),
  expires_at  timestamptz not null,
  used_at     timestamptz
);
alter table public.password_reset_tokens add column if not exists purpose text not null default 'RESET';
alter table public.password_reset_tokens drop constraint if exists password_reset_tokens_purpose_check;
alter table public.password_reset_tokens add constraint password_reset_tokens_purpose_check
  check (purpose in ('RESET', 'CHANGE', 'OTP'));
alter table public.password_reset_tokens add column if not exists attempts integer not null default 0;
create unique index if not exists password_reset_tokens_active_otp_idx
  on public.password_reset_tokens (user_id) where purpose = 'OTP' and used_at is null;
create index if not exists password_reset_tokens_user_idx on public.password_reset_tokens (user_id, created_at desc);


-- ---------------------------------------------------------------------
-- 9. ticket_details view (one fast query for every ticket list / page)
-- ---------------------------------------------------------------------
drop view if exists public.ticket_details;
create view public.ticket_details as
select
  t.ticket_id, t.ticket_number, t.title, t.description, t.location,
  t.priority, t.status, t.source,
  t.created_at, t.updated_at, t.due_at, t.response_due_at, t.first_response_at,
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
  t.asset_id,
  a.asset_tag,
  a.name        as asset_name,
  t.created_by,
  cb.full_name  as created_by_name,
  (t.due_at is not null and t.due_at < now()
     and t.status in ('OPEN', 'ASSIGNED', 'IN PROGRESS'))                       as is_overdue,
  (t.first_response_at is null and t.response_due_at is not null
     and t.response_due_at < now() and t.status in ('OPEN', 'ASSIGNED'))        as is_response_late,
  t.after_hours,
  -- queue order: 1 = most urgent. A ticket that waited past its response target moves up one step.
  -- Finished tickets (resolved / closed) get 9 so they sort last.
  (case when t.status in ('OPEN', 'ASSIGNED', 'IN PROGRESS', 'ON HOLD') then
      greatest(1,
        (case t.priority when 'URGENT' then 1 when 'HIGH' then 2 when 'NORMAL' then 3 else 4 end)
        - (case when t.first_response_at is null and t.response_due_at is not null
                     and t.response_due_at < now() and t.status in ('OPEN', 'ASSIGNED')
                then 1 else 0 end))
    else 9 end)                                                                 as queue_rank
from public.tickets t
join public.users r      on r.user_id = t.requester_id
join public.categories c on c.category_id = t.category_id
left join public.users s  on s.user_id = t.assigned_staff_id
left join public.users cb on cb.user_id = t.created_by
left join public.assets a on a.asset_id = t.asset_id;


-- ---------------------------------------------------------------------
-- 10. Security: only the Flask server (service role) may touch these tables
-- ---------------------------------------------------------------------
alter table public.categories            enable row level security;
alter table public.tickets               enable row level security;
alter table public.ticket_history        enable row level security;
alter table public.ticket_comments       enable row level security;
alter table public.notifications         enable row level security;
alter table public.audit_logs            enable row level security;
alter table public.system_settings       enable row level security;
alter table public.assets                enable row level security;
alter table public.staff_skills          enable row level security;
alter table public.kb_articles           enable row level security;
alter table public.kb_votes              enable row level security;
alter table public.announcements         enable row level security;
alter table public.password_history      enable row level security;
alter table public.password_reset_tokens enable row level security;
alter table public.office_closures      enable row level security;

revoke all on public.categories, public.tickets, public.ticket_history,
              public.ticket_comments, public.notifications, public.audit_logs,
              public.system_settings, public.assets, public.staff_skills,
              public.kb_articles, public.kb_votes, public.announcements,
              public.password_history,
              public.password_reset_tokens, public.office_closures, public.ticket_details
  from anon, authenticated;

grant all on all tables    in schema public to service_role;
grant all on all sequences in schema public to service_role;


-- ---------------------------------------------------------------------
-- 11. Time zone: show Philippine time in the Supabase dashboard / SQL editor
--     (Stored times are always exact; this only changes how they are displayed.)
-- ---------------------------------------------------------------------
do $$
begin
  execute format('alter database %I set timezone to %L', current_database(), 'Asia/Manila');
exception when others then
  raise notice 'Could not set the database time zone (not allowed here): %', sqlerrm;
end $$;


-- ---------------------------------------------------------------------
-- OPTIONAL hardening for public.users (read this first)
-- ---------------------------------------------------------------------
-- Your Flask server uses the service role for `users`, so the public "anon" key
-- does not need any access. To lock it down, run:
--   alter table public.users enable row level security;
--   revoke all on public.users from anon, authenticated;
-- Only do this if your sign-up trigger is "security definer" (the Supabase
-- default). Test a new registration afterwards. To undo:
--   grant select, insert, update on public.users to anon, authenticated;
--   alter table public.users disable row level security;


-- ---------------------------------------------------------------------
-- 12. Make the new tables visible to the app right away
--     (If the app says a table is "not in the schema cache", this fixes it.)
-- ---------------------------------------------------------------------
notify pgrst, 'reload schema';

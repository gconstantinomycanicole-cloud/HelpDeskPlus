# HelpDesk+  |  Marikina Polytechnic College
Smart campus IT help desk: tickets, smart assignment, QR-labelled equipment, Help Center,
announcements, service targets, reports (PDF / CSV) and privacy tools. Flask + Supabase.

## Run it
1. `python -m pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill it in.
3. Supabase > SQL Editor: paste and run all of `schema.sql` (safe to run again).
4. Supabase > Authentication > Providers > Email: turn ON "Confirm email".
5. `python app.py` then open http://127.0.0.1:5000
6. Sign in as admin, open **System Health**. Every line should say OK.

## If you see "Internal Server Error" or "Something went wrong"
- Run the latest `schema.sql` again, then open Admin > System Health.
- Errors are written to `logs/helpdesk.log`. The error page shows a reference code you can search for there.

## Files
```
app.py       app setup, security headers, login / register / password recovery, dashboards
core.py      shared helpers (database, validation, notifications, settings, smart assignment)
tickets.py   submit, queue, assign, on hold, walk-in logging, comments, close / re-open
account.py   profile, change password (email confirmed), on duty, delete account, notifications
admin.py     users, categories, announcements, reports (PDF/CSV/print), settings, health, activity log
kb.py        Help Center (self-help articles)
assets.py    equipment registry, QR codes, printable label sheets
mailer.py    email sending
schema.sql   database tables, rules, indexes, view, security, time zone
templates/ static/
```

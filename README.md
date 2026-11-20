# HelpDesk+  |  Marikina Polytechnic College
IT Help Desk Ticketing and Support Management System (Flask + Supabase).

## Run it
1. `pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill it in (Supabase keys, SMTP email, APP_BASE_URL).
3. Supabase > SQL Editor: paste and run all of `schema.sql` (safe to run again).
4. Supabase > Authentication > Providers > Email: turn ON "Confirm email".
5. `python app.py`, then open http://127.0.0.1:5000

## Files
```
app.py        app setup, security headers, login / register / password recovery
core.py       shared helpers (database, validation, notifications, settings)
tickets.py    submit, queue, assign, update, comment, close / re-open
account.py    profile, change password (email confirmed), notifications
admin.py      users, categories, reports (CSV / print), settings, activity log
mailer.py     email sending
schema.sql    database tables, rules, indexes, view, security
templates/ static/
```

## Who can do what
- Requester (student / faculty / staff): submit tickets, follow them, comment, confirm or re-open, edit profile.
- IT Staff: ticket queue, accept tickets, update status with notes, internal notes, assigned tickets.
- Admin: everything above plus approve accounts, create IT staff, categories, reports, settings, activity log.

## Password safety
- Forgot password: email link (one use, 30 minutes) OR security questions; a "password updated" email follows.
- Change password (signed in): current password, then an email confirmation link, then a "password updated" email.
- Reset tokens and passwords are stored only as hashes (`password_reset_tokens`, `password_history`).
- Emails contain links only. No attachments. Links use APP_BASE_URL, never the request's Host header.

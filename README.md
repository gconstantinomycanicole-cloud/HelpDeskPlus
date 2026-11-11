# HelpDesk+ (Marikina Polytechnic College)

## Setup
1. `pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and fill it in (Supabase keys + SMTP email settings).
3. Paste `schema.sql` into the Supabase SQL editor and run it (safe to re-run).
4. In Supabase: Authentication > Providers > Email > turn ON "Confirm email".
5. `python app.py`, then open http://127.0.0.1:5000 (never open the .html files directly).

## Account workflow
- Student / Faculty / Staff: register -> verify email -> PENDING -> admin approves -> log in.
- IT Staff: created by the admin (Create IT Staff page, role STAFF) -> log in.
- Admin: created manually in Supabase; manages everything from the dashboard.

## What each user type enters at registration
- Student: Student Number, Program / Course, Year Level.
- Faculty: Employee ID, College / Department.
- Staff: Employee ID, Office / Unit.
IDs must be unique. The admin sees these details when approving an account.

## Forgot password
Choose one of two methods:
- Email link: a one-time link (30 minutes) is emailed; set a new password; a "password updated" email follows.
- Security questions: answer the 3 questions; set a new password; a "password updated" email follows.

Without SMTP settings, emails are printed in the terminal while running `python app.py` (debug mode).

## Database tables added
- `password_history`: HASHED passwords + how/when they changed (blocks reuse of the last 5).
- `password_reset_tokens`: hashed one-time reset tokens.
- `security_answers`: hashed security answers.

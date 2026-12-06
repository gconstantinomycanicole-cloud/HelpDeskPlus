"""HelpDesk+  |  ICT Help Desk Ticketing and Support Management System
Marikina Polytechnic College

Main application file. Run it with:   python app.py

  app.py      app setup, security headers, login / register / password recovery
  core.py     shared helpers (database, validation, notifications, settings)
  tickets.py  ticket submission, queue, assignment, status updates, comments
  account.py  profile, change password (email confirmed), notifications
  admin.py    users, categories, reports, settings, activity log
  mailer.py   sending email
"""
import gzip
import logging
import os
import secrets
import uuid
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler

from flask import (
    Flask, render_template, request, redirect, url_for, session, flash, g, jsonify
)

from core import *  # noqa: F401,F403  (shared helpers and constants)
from core import (
    EmailLinkError, now_iso, _MISS,
)

app = Flask(__name__)
app.secret_key = os.getenv(
    "FLASK_SECRET_KEY", "local-development-key-change-before-deployment"
)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Set SESSION_COOKIE_SECURE=true in .env once the site runs on https://
    SESSION_COOKIE_SECURE=os.getenv("SESSION_COOKIE_SECURE", "").lower() in ("1", "true", "yes"),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    SESSION_REFRESH_EACH_REQUEST=False,
    MAX_CONTENT_LENGTH=6 * 1024 * 1024,
    SEND_FILE_MAX_AGE_DEFAULT=timedelta(days=30),   # css/js are cached (see url_defaults below)
)

# ------------------------------------------------------------------ #
#  Logging: every error is written to logs/helpdesk.log              #
# ------------------------------------------------------------------ #
try:
    os.makedirs(os.path.join(app.root_path, "logs"), exist_ok=True)
    _handler = RotatingFileHandler(os.path.join(app.root_path, "logs", "helpdesk.log"),
                                   maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    app.logger.addHandler(_handler)
    app.logger.setLevel(logging.INFO)
    logging.getLogger("mailer").addHandler(_handler)   # email errors go to the same log file
except OSError:                      # read-only hosting: the terminal log is enough
    pass
if app.secret_key == "local-development-key-change-before-deployment":
    app.logger.warning("FLASK_SECRET_KEY is not set. Set a long random value in .env.")

# ------------------------------------------------------------------ #
#  Template helpers                                                  #
# ------------------------------------------------------------------ #
from campus_locations import BUILDINGS, FACULTIES, OFFICES, location_fields
app.jinja_env.globals.update(
    buildings_list=BUILDINGS, faculties_list=FACULTIES, offices_list=OFFICES, location_fields=location_fields,
    affiliation_options=affiliation_options,
    role_of=role_of, status_of=status_of, role_label=role_label,
    csrf_token=csrf_token, fmt_hours=fmt_hours,
    recovery_available=recovery_available, is_main_admin=is_main_admin, is_online=is_online, last_seen_text=last_seen_text,
    office_status=office_status, office_summary=office_summary,
    PRIORITIES=PRIORITIES, PRIORITY_HELP=PRIORITY_HELP, SOURCES=SOURCES,
    ASSET_STATUSES=ASSET_STATUSES, ASSET_TYPES_LIST=ASSET_TYPES,
    TICKET_STATUSES=TICKET_STATUSES, STATUS_LABELS=STATUS_LABELS,
    setting=lambda key, default="": get_settings().get(key, default),
)
app.jinja_env.filters.update(
    dt=fmt_dt, dday=fmt_day,
    slug=lambda s: str(s or "").lower().replace(" ", "-"),
)


_static_versions = {}


@app.url_defaults
def version_static_files(endpoint, values):
    """/static/css/style.css?v=123456: cached for a month, refreshed when the file changes."""
    if endpoint == "static" and "filename" in values and "v" not in values:
        try:
            values["v"] = int(os.path.getmtime(os.path.join(app.static_folder, values["filename"])))
        except OSError:
            pass


@app.context_processor
def inject_globals():
    profile = g.get("profile")
    nav_user = None
    if profile:
        name = profile.get("full_name") or profile.get("username") or "User"
        parts = name.split()
        nav_user = {
            "name": name,
            "initials": "".join(p[0] for p in parts[:2]).upper() or "U",
            "role": role_of(profile),
            "role_label": role_label(profile),
            "unread": unread_count(profile["user_id"]),
        }
    banners = active_announcements() if profile else []
    answered = set()
    if banners and nav_user["role"] == ROLE_REQUESTER:
        try:
            votes = (get_admin_client().table("announcement_votes").select("announcement_id")
                     .eq("user_id",profile["user_id"]).in_("announcement_id",[a["announcement_id"] for a in banners]).execute())
            answered = {v["announcement_id"] for v in votes.data or []}
        except Exception:
            app.logger.exception("Could not load announcement feedback status")
    return {
        "answered_announcements": answered,
        "current_year": datetime.now().year,
        "nav_user": nav_user,
        "secondary_admin": bool(profile and is_secondary_admin(profile)),
        "user_types": USER_TYPES,
        "csp_nonce": g.get("csp_nonce", ""),
        "announcements": banners,
        "tz_name": tz_label() if profile else "",
    }


# ------------------------------------------------------------------ #
#  Security: CSRF, headers (CSP), caching                            #
# ------------------------------------------------------------------ #
@app.before_request
def security_before():
    g.csp_nonce = secrets.token_urlsafe(16)
    if request.routing_exception is not None:
        return
    if session.get("access_token") and time.time() >= session.get("expires_at", 0):
        session.clear()
    if session.get("access_token") and request.endpoint != "static":
        sid = session.get("tab_id")
        now = datetime.now(timezone.utc)
        active = None
        if sid:
            rows = (get_admin_client().table("login_sessions").select("id,closing_at")
                    .eq("id", sid).eq("user_id", session.get("user_id"))
                    .gt("expires_at", now.isoformat()).limit(1).execute().data)
            active = rows[0] if rows else None
        if not active or (active["closing_at"] and parse_ts(active["closing_at"]) <= now):
            session.clear()
            if request.endpoint not in ("login", "home"):
                return redirect(url_for("login"))
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        expected = session.get("_csrf", "")
        if not expected or not secrets.compare_digest(sent, expected):
            flash("Your session expired. Please try again.", "error")
            return redirect(url_for("home"))


COMPRESSIBLE = ("text/", "application/json", "application/javascript", "image/svg+xml")


def compress(response):
    """gzip text responses: pages load much faster on slow connections."""
    if (response.status_code != 200 or "Content-Encoding" in response.headers
            or "gzip" not in request.headers.get("Accept-Encoding", "")
            or not (response.mimetype or "").startswith(COMPRESSIBLE)):
        return response
    response.direct_passthrough = False
    data = response.get_data()
    if len(data) < 600:
        return response
    response.set_data(gzip.compress(data, 5))
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Vary"] = "Accept-Encoding"
    return response


@app.after_request
def security_after(response):
    if request.endpoint == "static":
        return compress(response)
    # Signed-in pages load a tiny script that keeps "online now" accurate (see static/js/presence.js).
    if (response.status_code == 200 and (response.mimetype or "") == "text/html"
            and session.get("access_token")):
        try:
            body = response.get_data(as_text=True)
            head, sep, tail = body.rpartition("</body>")
            if sep and "js/presence.js" not in body:
                tag = f'<script src="{url_for("static", filename="js/presence.js")}" defer></script>'
                response.direct_passthrough = False
                response.set_data(head + tag + sep + tail)
        except Exception:
            app.logger.exception("Could not add the presence script")
    nonce = g.get("csp_nonce", "")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    # camera=(self) lets our own pages open the camera for the QR scanner
    response.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{nonce}'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; media-src 'self' blob:; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'self'; "
        "object-src 'none'"
    )
    if request.is_secure:
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return compress(response)


@app.errorhandler(403)
def forbidden(_):
    return render_template(
        "error.html", code=403, title="No access",
        message="Your account does not have permission to open this page.",
    ), 403


@app.errorhandler(404)
def not_found(_):
    return ('<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Page not found</title><main><h1>Page not found</h1>'
            '<p>Check the address and type it again.</p></main></html>'), 404


@app.errorhandler(Exception)
def unexpected_error(exc):
    """Any unexpected crash: log the details with a reference code and show a friendly page."""
    if isinstance(exc, HTTPException):
        return exc
    if app.debug:
        raise exc                      # keep Flask's debugger while developing
    ref = secrets.token_hex(4).upper()
    app.logger.error("Unhandled error [%s] %s %s", ref, request.method, request.path, exc_info=exc)
    try:
        return render_template(
            "error.html", code=500, title="Something went wrong", ref=ref,
            message="Sorry, something unexpected happened. Nothing was lost. Please try again. "
                    "If it keeps happening, tell the administrator and mention the reference code below.",
        ), 500
    except Exception:
        return f"Something went wrong. Reference code: {ref}", 500


@app.errorhandler(413)
def too_large(_):
    return render_template(
        "error.html", code=413, title="Request too large",
        message="That request was too large. HelpDesk+ does not accept file uploads.",
    ), 413


# ------------------------------------------------------------------ #
#  Public pages, register, login, password recovery                  #
# ------------------------------------------------------------------ #
@app.route("/")
def home():
    if session.get("access_token"):
        return redirect(url_for("dashboard"))
    return render_template("index.html")

# ------------------------------------------------------------------ #
#  Register  (Student / Faculty / Staff)                             #
# ------------------------------------------------------------------ #
@app.route("/register", methods=["GET", "POST"])
def register():
    if session.get("access_token"):
        return redirect(url_for("dashboard"))
    if not setting_on("registration_open"):
        flash("Registration is currently closed. Please contact the ICT office.", "error")
        return redirect(url_for("login"))

    errors, values = {}, {}

    if request.method == "POST":
        f = request.form
        values, full_name = parse_name(f, errors, new_account=True)

        user_type = f.get("user_type", "").upper()
        username = clean_username(f.get("username", ""))
        email = f.get("email", "").strip().lower()
        password = f.get("password", "")
        confirm = f.get("confirm_password", "")
        values.update({
            "user_type": user_type, "username": username, "email": email,
        })

        if user_type not in USER_TYPES:
            errors["user_type"] = "Select what type of user you are."

        aff_values, aff_fields = parse_affiliation(f, user_type, errors)
        values.update(aff_values)
        values["consent"] = f.get("consent") == "on"
        if not values["consent"]:
            errors["consent"] = "Please read and accept the Privacy Notice to create an account."

        if not username:
            errors["username"] = "Please choose a username."
        elif not NEW_USERNAME_RE.fullmatch(username):
            errors["username"] = USERNAME_RULE

        if f.get("email", "")[:1].isspace():
            errors["email"] = "Start your email address without a space."
        elif not email:
            errors["email"] = "Please enter your email address."
        elif not GMAIL_RE.fullmatch(email):
            errors["email"] = "Enter a valid Gmail address, e.g. name@gmail.com."

        if not password:
            errors["password"] = "Please create a password."
        elif password_error(password):
            errors["password"] = password_error(password)

        if not confirm:
            errors["confirm_password"] = "Please confirm your password."
        elif confirm != password:
            errors["confirm_password"] = "Passwords do not match."

        if not errors and not admin_available():
            errors["form"] = (
                "Registration is not fully configured yet "
                "(missing SUPABASE_SERVICE_KEY)."
            )

        if not errors:
            try:
                if find_user(username):
                    errors["username"] = "That username is already taken."
                if find_user(email):
                    errors["email"] = "This email is already registered."
                if aff_fields and find_by_id_number(aff_fields["id_number"]):
                    key = "student_number" if user_type == "STUDENT" else "employee_id"
                    errors[key] = (
                        "This ID is already registered. Contact the ICT "
                        "office if you think this is a mistake."
                    )
            except Exception:
                app.logger.exception("Duplicate check failed")
                errors["form"] = "Could not verify your account details. Please try again."

        if not errors:
            uid = None
            profile_saved = False
            try:
                options = {"data": {
                    "full_name": full_name,
                    "username": username,
                    "first_name": values["first_name"],
                    "middle_name": values["middle_name"],
                    "surname": values["surname"],
                    "user_type": user_type,
                }}
                # After the person opens the confirmation email they land on our
                # "email confirmed" page (the address must be in Supabase > Authentication
                # > URL Configuration > Redirect URLs).
                confirmed_url = safe_app_url("email_confirmed")
                if confirmed_url:
                    options["email_redirect_to"] = confirmed_url
                result = get_supabase().auth.sign_up({
                    "email": email,
                    "password": password,
                    "options": options,
                })

                if result.user is None or result.user.identities == []:
                    errors["email"] = "This email is already registered."
                else:
                    uid = result.user.id
                    # New accounts always start as PENDING until approved.
                    # Supabase tells us straight away if confirmation is switched off.
                    confirmed_now = bool(getattr(result.user, "email_confirmed_at", None))
                    save_profile(
                        uid,
                        {"user_type": user_type, "status": STATUS_PENDING,
                         "consent_at": now_iso(),
                         "email_confirmed_at": now_iso() if confirmed_now else None,
                         "first_name": values["first_name"],
                         "middle_name": values["middle_name"] or None,
                         "surname": values["surname"],
                         **aff_fields},
                        base={"full_name": full_name, "username": username,
                              "email": email},
                    )
                    profile_saved = True
                    record_password(uid, password, "registration")
                    if confirmed_now:
                        announce_registration(uid)
                        flash("Account created. Please wait for an administrator to approve "
                              "your account. We will email you the result.", "success")
                    else:
                        # The administrators are told only AFTER the confirmation link is opened
                        # (see sync_email_confirmations in core.py).
                        flash(f"Account created. Step 1: open the confirmation link we sent to "
                              f"{mask_email(email)}. Step 2: after that, your request goes to an "
                              f"administrator for approval.", "success")
                    return redirect(url_for("login"))

            except Exception as exc:
                app.logger.exception("Registration failed")
                if uid and not profile_saved:
                    try:
                        get_admin_client().auth.admin.delete_user(uid)
                    except Exception:
                        app.logger.exception("Could not roll back registration")
                if "users_username" in str(exc):
                    errors["username"] = "That username is already taken."
                elif "users_id_number" in str(exc):
                    errors["student_number" if user_type == "STUDENT" else "employee_id"] = "This ID is already registered."
                elif "already" in str(exc).lower():
                    errors["email"] = "This email is already registered."
                else:
                    errors["form"] = (
                        "Registration failed. Please check your details "
                        "and try again."
                    )

    return render_template(
        "register.html", errors=errors, values=values,
        year_levels=YEAR_LEVELS,
    )

# ------------------------------------------------------------------ #
#  Login  (everyone: requesters, ICT staff, admin)                    #
# ------------------------------------------------------------------ #
@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("access_token"):
        return redirect(url_for("dashboard"))

    errors, values = {}, {}

    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")
        values = {"identifier": identifier}
        email = identifier if "@" in identifier else None

        if not identifier:
            errors["identifier"] = "Please enter your username or email."
        elif "@" in identifier:
            if not EMAIL_RE.match(identifier):
                errors["identifier"] = "Enter a valid email address."
        elif not USERNAME_RE.match(identifier):
            errors["identifier"] = (
                "Usernames use letters, numbers, dots and underscores "
                "(2-30 characters)."
            )

        if not password:
            errors["password"] = "Please enter your password."

        rl_key = f"login:{request.remote_addr}:{identifier.lower()}"
        if not errors and rate_blocked(rl_key, 5, 600):
            errors["form"] = (
                "Too many failed attempts. Please wait a few minutes "
                "and try again."
            )

        if not errors:
            try:
                if "@" not in identifier and not admin_available():
                    errors["identifier"] = "Username login is unavailable. Use your email."
                else:
                    email = identifier
                    if "@" not in identifier:
                        match = find_user(identifier)
                        email = match["email"] if match else None

                    if email is None:
                        rate_hit(rl_key)
                        errors["form"] = "Invalid username or password."
                    else:
                        result = get_supabase().auth.sign_in_with_password(
                            {"email": email, "password": password}
                        )
                        profile = load_profile(result.user.id, fresh=True)
                        if profile is None:
                            errors["form"] = (
                                "Your profile could not be found. "
                                "Please contact the administrator."
                            )
                        elif status_of(profile) == STATUS_DELETED:
                            if recover_deleted(profile, "OWNER"):
                                email_event(profile, "Your HelpDesk+ account has been restored",
                                            "Your account has been restored",
                                            "Your account has been restored and is awaiting administrator approval. "
                                            "You can sign in after it is approved.", kind="account")
                                notify_roles([ROLE_ADMIN], "Account restoration requested",
                                             "A returning user is waiting for approval in Manage Users.", subject_user_id=profile["user_id"])
                                errors["form"] = "Restoration requested. Wait for an administrator to approve your account."
                            elif profile.get("deleted_via") == "ADMIN":
                                errors["form"] = ("Your account was deleted by an administrator. "
                                                  "If you have questions about your account, please visit the ICT Office.")
                            else:
                                errors["form"] = "This deleted account cannot be restored."
                        elif status_of(profile) != STATUS_ACTIVE:
                            if status_of(profile) == STATUS_PENDING and not profile.get("email_confirmed_at"):
                                # signing in proves the email was confirmed: tell the administrators now
                                mark_email_confirmed(result.user.id)
                            errors["form"] = STATUS_MESSAGES.get(
                                status_of(profile),
                                STATUS_MESSAGES[STATUS_PENDING],
                            )
                        else:
                            rate_reset(rl_key)
                            start_session(result.user, result.session, profile, remember=request.form.get("remember") == "on")
                            try:
                                get_admin_client().table("users") \
                                    .update({"last_login_at": now_iso()}) \
                                    .eq("user_id", result.user.id).execute()
                            except Exception:
                                app.logger.exception("Could not save last login")
                            flash(
                                f"Welcome back, "
                                f"{profile.get('full_name') or profile.get('username')}!",
                                "success",
                            )
                            return redirect(url_for("dashboard"))
            except Exception as exc:
                app.logger.exception("Login failed")
                rate_hit(rl_key)
                if "not confirmed" in str(exc).lower():
                    # the link may have expired: send a new one instead of leaving them stuck
                    errors["form"] = resend_confirmation_email(email)
                else:
                    errors["form"] = "Invalid username/email or password."

    return render_template("login.html", errors=errors, values=values)

# ------------------------------------------------------------------ #
#  Forgot password: one-time email code          #
# ------------------------------------------------------------------ #
@app.post("/login/remember-option")
def remember_option():
    identifier = request.form.get("identifier", "").strip()
    if not (USERNAME_RE.fullmatch(identifier) or (len(identifier) <= 254 and EMAIL_RE.fullmatch(identifier))):
        return jsonify(available=False)
    key = f"device-option:{request.remote_addr}"
    if rate_blocked(key, 90, 60):
        return jsonify(available=False), 429
    rate_hit(key)
    column = "email" if "@" in identifier else "username"
    value = identifier.lower() if column == "email" else identifier
    result = get_admin_client().table("users").select("role").eq(column, value).limit(1).execute()
    return jsonify(available=not result.data or role_of(result.data[0]) != ROLE_ADMIN)

def get_reset(*stages):
    state = session.get("reset")
    if (not state or state.get("stage") not in stages
            or state.get("exp", 0) < time.time()):
        session.pop("reset", None)
        return None
    return state

def restart_recovery():
    flash("Please start the recovery process again.", "error")
    return redirect(url_for("forgot_password"))

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if session.get("access_token"):
        return redirect(url_for("dashboard"))

    errors, values = {}, {}
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        values["email"] = email
        if not EMAIL_RE.fullmatch(email):
            errors["email"] = "Enter the email address registered to your account."
        elif not admin_available():
            errors["form"] = "Password recovery is not configured yet."

        if not errors:
            session.pop("reset", None)
            limit = f"recover:{request.remote_addr}"
            if rate_blocked(limit, 10, 600):
                errors["form"] = "Too many requests. Please wait a few minutes."
            else:
                rate_hit(limit)
                return send_recovery_code(email)

    return render_template(
        "forgot_password.html", step="identify", errors=errors, values=values
    )

def send_recovery_code(email):
    challenge = str(uuid.uuid4())
    try:
        user = find_user(email)
        if user and not user["email"].endswith("@deleted.invalid"):
            issued = create_reset_code(user["user_id"])
            if issued:
                challenge, code = issued
                result = mailer.send_reset_code(user["email"], code, RESET_CODE_MINUTES)
                if result == "failed":
                    app.logger.warning("Password recovery email could not be sent")
    except Exception:
        app.logger.exception("Password recovery email failed")

    session["reset"] = {
        "stage": "otp", "challenge": challenge, "email": email,
        "exp": time.time() + RESET_CODE_MINUTES * 60,
    }
    return redirect(url_for("forgot_verify"))

@app.route("/forgot-password/verify", methods=["GET", "POST"])
def forgot_verify():
    if session.get("access_token"):
        return redirect(url_for("dashboard"))
    state = get_reset("otp")
    if not state:
        return restart_recovery()

    errors = {}
    if request.method == "POST":
        if request.form.get("resend"):
            limit = f"recover:{request.remote_addr}"
            if not rate_blocked(limit, 10, 600):
                rate_hit(limit)
                return send_recovery_code(state["email"])
            errors["form"] = "Too many requests. Please wait a few minutes."
        else:
            digits = request.form.getlist("code_digit")
            code = ("".join(digits) if len(digits) == 6 and all(len(d) == 1 for d in digits)
                    else request.form.get("code", "").strip())
            if not re.fullmatch(r"[0-9]{6}", code):
                errors["code"] = "Enter the six-digit code."
            else:
                try:
                    grant = verify_reset_code(state["challenge"], code)
                except Exception:
                    app.logger.exception("Password recovery code verification failed")
                    grant = None
                if grant:
                    session["reset"] = {
                        "stage": "otp_verified", "challenge": state["challenge"],
                        "grant": grant, "exp": time.time() + RESET_CODE_MINUTES * 60,
                    }
                    return redirect(url_for("forgot_reset"))
                errors["code"] = "This code is invalid or has expired. Request a new code if needed."

    return render_template(
        "forgot_password.html", step="verify", errors=errors, values={},
        minutes=RESET_CODE_MINUTES,
    )

@app.route("/forgot-password/reset", methods=["GET", "POST"])
def forgot_reset():
    if session.get("access_token"):
        return redirect(url_for("dashboard"))
    state = get_reset("otp_verified")
    if not state:
        return restart_recovery()

    errors = {}
    if request.method == "POST":
        password = validate_new_password(request.form, errors)
        if not errors:
            try:
                record = claim_reset_grant(state["challenge"], state["grant"])
                if not record:
                    return restart_recovery()
                error, emailed = change_password(record["user_id"], password, "email_otp")
                if error:
                    release_reset_grant(record)
                    errors["password"] = error
                else:
                    session.pop("reset", None)
                    flash(
                        "Password updated"
                        + (" and a confirmation email was sent. " if emailed else ". ")
                        + "You can now log in.",
                        "success",
                    )
                    return redirect(url_for("login"))
            except Exception:
                app.logger.exception("Password reset failed")
                return restart_recovery()

    return render_template(
        "forgot_password.html", step="reset", errors=errors, values={}
    )

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_with_token(token):
    """New password after clicking the link that was emailed."""
    try:
        record = find_valid_token(token)
    except Exception:
        app.logger.exception("Token lookup failed")
        record = None
    if not record:
        return render_template(
            "forgot_password.html", step="invalid", errors={}, values={}
        ), 400

    errors = {}

    if request.method == "POST":
        password = validate_new_password(request.form, errors)
        if not errors:
            error, emailed = change_password(
                record["user_id"], password, "email_link"
            )
            if error:
                errors["password"] = error
            else:
                try:
                    burn_tokens(record["user_id"])
                except Exception:
                    app.logger.exception("Could not close reset tokens")
                session.pop("reset", None)
                flash(
                    "Password updated"
                    + (" and a confirmation email was sent. " if emailed else ". ")
                    + "You can now log in.",
                    "success",
                )
                return redirect(url_for("login"))

    return render_template(
        "forgot_password.html", step="reset", errors=errors, values={}
    )


# ------------------------------------------------------------------ #
#  Dashboard (different for requester, ICT staff and admin)           #
# ------------------------------------------------------------------ #
TICKET_COLS = (
    "ticket_id, ticket_number, title, status, priority, created_at, due_at, "
    "is_overdue, is_response_late, category_name, staff_name, requester_name, assigned_staff_id"
)


def hotspots(db):
    """Places with several unsolved tickets: the quickest way to spot an outage."""
    rows = (
        db.table("ticket_details").select("location, category_name")
        .in_("status", list(ACTIVE_STATUSES)).limit(2000).execute()
    ).data or []
    groups = {}
    for r in rows:
        key = ((r.get("location") or "").strip().lower(), r["category_name"])
        if key[0]:
            groups.setdefault(key, [r["location"].strip(), r["category_name"], 0])[2] += 1
    ranked = sorted((g_ for g_ in groups.values() if g_[2] >= 2), key=lambda x: -x[2])
    return ranked[:5]


@app.route("/dashboard")
@login_required
def dashboard():
    profile = g.profile
    role = role_of(profile)
    uid = profile["user_id"]
    parts = (profile.get("full_name") or profile.get("username") or "User").split()
    ctx = {"profile": profile, "first_name": parts[0]}
    db = get_admin_client()
    tz = local_tz()

    try:
        if role == ROLE_REQUESTER:
            rows = (
                db.table("ticket_details").select(TICKET_COLS)
                .eq("requester_id", uid).order("created_at", desc=True)
                .limit(500).execute()
            ).data or []
            by = lambda *s_: sum(1 for r in rows if r["status"] in s_)
            ctx["counts"] = {
                "open": by("OPEN", "ASSIGNED"), "progress": by("IN PROGRESS", "ON HOLD"),
                "resolved": by("RESOLVED"), "total": len(rows),
            }
            ctx["recent"] = rows[:5]

        elif role == ROLE_STAFF:
            month_start = datetime.now(tz).replace(
                day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
            mine, unassigned, done, hot = run_parallel(
                lambda: (db.table("ticket_details").select(TICKET_COLS)
                         .eq("assigned_staff_id", uid).in_("status", list(ACTIVE_STATUSES))
                         .order("due_at").limit(200).execute()).data or [],
                lambda: (db.table("ticket_details").select("ticket_id")
                         .is_("assigned_staff_id", "null").eq("status", "OPEN").limit(500).execute()).data or [],
                lambda: (db.table("ticket_details").select("ticket_id")
                         .eq("assigned_staff_id", uid).gte("resolved_at", month_start)
                         .limit(1000).execute()).data or [],
                lambda: hotspots(db),
            )
            ctx["counts"] = {
                "assigned": len(mine),
                "progress": sum(1 for r in mine if r["status"] == "IN PROGRESS"),
                "overdue": sum(1 for r in mine if r.get("is_overdue")),
                "unassigned": len(unassigned),
                "resolved_month": len(done),
                "late_response": sum(1 for r in mine if r.get("is_response_late")),
            }
            ctx["recent"] = mine[:6]
            ctx["hotspots"] = hot

        else:  # ADMIN: the heavy numbers are cached for 15 seconds
            raw = cache_get("dash:admin", 15)
            if raw is _MISS:
                raw = cache_set("dash:admin", tuple(run_parallel(
                    lambda: fetch_users(),
                    lambda: (db.table("ticket_details")
                             .select("status, is_overdue, assigned_staff_id, resolved_at")
                             .limit(5000).execute()).data or [],
                    lambda: (db.table("ticket_details").select(TICKET_COLS)
                             .order("created_at", desc=True).limit(6).execute()).data or [],
                    lambda: hotspots(db),
                )))
            users, tickets, recent, hot = raw
            week_ago = datetime.now(tz) - timedelta(days=7)

            def resolved_recently(row):
                ts = parse_ts(row.get("resolved_at"))
                return bool(ts and ts >= week_ago)

            confirmed_pending = [u for u in users if status_of(u) == STATUS_PENDING
                                 and u.get("email_confirmed_at")]
            on_duty = [u for u in users if role_of(u) == ROLE_STAFF
                       and status_of(u) == STATUS_ACTIVE and u.get("is_available", True)
                       and is_online(u)] if is_open_at() else []
            ctx["stats"] = {
                # only registrations whose email link was opened are waiting for the admin
                "pending": len(confirmed_pending),
                "awaiting_email": sum(1 for u in users if status_of(u) == STATUS_PENDING
                                      and not u.get("email_confirmed_at")),
                "active": sum(1 for u in users if status_of(u) == STATUS_ACTIVE),
                "staff": sum(1 for u in users if role_of(u) == ROLE_STAFF and status_of(u) == STATUS_ACTIVE),
                "total": len(users),
                "tickets": len(tickets),
                "open": sum(1 for t in tickets if t["status"] in ACTIVE_STATUSES),
                "unassigned": sum(1 for t in tickets if t["status"] == "OPEN" and not t["assigned_staff_id"]),
                "overdue": sum(1 for t in tickets if t.get("is_overdue")),
                "resolved_week": sum(1 for t in tickets if resolved_recently(t)),
                # on duty = switched on duty, signed in right now, and the office is open
                "on_duty": len(on_duty),
            }
            ctx["pending"] = confirmed_pending[:5]
            ctx["on_duty_staff"] = sorted(
                ({"name": u.get("full_name") or u.get("username") or "", "username": u.get("username") or "",
                  "department": u.get("department") or ""} for u in on_duty),
                key=lambda p: p["name"].lower())
            ctx["office_open"] = bool(is_open_at())
            ctx["recent"] = recent
            ctx["hotspots"] = hot
    except Exception:
        app.logger.exception("Dashboard data failed")
        flash("Some dashboard information could not be loaded.", "error")

    # Whatever happened above, the page always has something to show.
    ctx.setdefault("recent", [])
    ctx.setdefault("hotspots", [])
    if role == ROLE_REQUESTER:
        ctx.setdefault("counts", {"open": 0, "progress": 0, "resolved": 0, "total": 0})
    elif role == ROLE_STAFF:
        ctx.setdefault("counts", {"assigned": 0, "progress": 0, "overdue": 0, "unassigned": 0,
                                  "resolved_month": 0, "late_response": 0})
    else:
        ctx.setdefault("stats", {"pending": 0, "active": 0, "staff": 0, "total": 0, "tickets": 0, "open": 0,
                                 "unassigned": 0, "overdue": 0, "resolved_week": 0, "on_duty": 0,
                                 "awaiting_email": 0})
        ctx.setdefault("pending", [])
        ctx.setdefault("on_duty_staff", [])
        ctx.setdefault("office_open", True)

    return render_template("dashboard.html", **ctx)


# ------------------------------------------------------------------ #
#  Logout                                                            #
# ------------------------------------------------------------------ #
@app.post("/session/page")
def session_page():
    sid = session.get("tab_id")
    if not sid or session.permanent:
        return "", 403
    page = request.form.get("page", "")
    if not re.fullmatch(r"[a-f0-9-]{36}", page):
        return "", 400
    rows = get_admin_client().table("login_sessions")
    if request.form.get("event") == "open":
        # The heartbeat bounds stale sessions if a browser is killed before sending close.
        lease = datetime.now(timezone.utc) + timedelta(minutes=5)
        rows.update({"page_id": page, "closing_at": lease.isoformat()}).eq("id", sid).execute()
    elif request.form.get("event") == "close":
        # Navigation and refresh open a replacement page. A stale close event
        # must never revoke a newer page in the same signed-in session.
        deadline = datetime.now(timezone.utc) + timedelta(seconds=20)
        rows.update({"closing_at": deadline.isoformat()}).eq("id", sid).eq("page_id", page).execute()
    else:
        return "", 400
    return "", 204

@app.route("/logout", methods=["POST"])
def logout():
    if session.get("tab_id"):
        get_admin_client().table("login_sessions").delete().eq("id", session["tab_id"]).execute()
    if session.get("user_id"):
        clear_presence(session.get("user_id"))
    session.clear()
    flash("You have logged out.", "success")
    return redirect(url_for("home"))


# ------------------------------------------------------------------ #
#  Public pages                                                      #
# ------------------------------------------------------------------ #
@app.route("/presence/ping")
def presence_ping():
    """Called every minute by static/js/presence.js while a signed-in page is open and visible."""
    uid = session.get("user_id")
    profile = load_profile(uid) if uid and session.get("access_token") else None
    if not profile or status_of(profile) != STATUS_ACTIVE:
        return jsonify(ok=False), 401
    touch_presence(uid)
    if role_of(profile) in (ROLE_STAFF, ROLE_ADMIN):
        get_admin_client().rpc("team_duty", {"p_user":uid, "p_action":"refresh"}).execute()
    if role_of(profile) == ROLE_STAFF or is_main_admin(profile):
        maybe_assign_waiting()
    return jsonify(ok=True)


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/email-confirmed")
def email_confirmed():
    """Where the confirmation email sends people. The page itself shows the result.
    Opening the link is also the moment the administrators get told about the registration."""
    try:
        sync_email_confirmations(force=True)
    except Exception:
        app.logger.exception("Could not check email confirmations")
    return render_template("email_confirmed.html")


@app.route("/guide")
def guide():
    return render_template("guide.html")


@app.route("/healthz")
def healthz():
    """For hosting services: answers 'ok' while the app is running."""
    return "ok", 200, {"Content-Type": "text/plain"}


# ------------------------------------------------------------------ #
#  Feature modules                                                   #
# ------------------------------------------------------------------ #
from tickets import bp as tickets_bp      # noqa: E402
from account import bp as account_bp      # noqa: E402
from admin import bp as admin_bp          # noqa: E402
from kb import bp as kb_bp                # noqa: E402
from assets import bp as assets_bp        # noqa: E402

app.register_blueprint(tickets_bp)
app.register_blueprint(account_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(kb_bp)
app.register_blueprint(assets_bp)


if __name__ == "__main__":
    app.run(debug=True)

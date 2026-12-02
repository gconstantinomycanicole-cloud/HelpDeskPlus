"""HelpDesk+  |  IT Help Desk Ticketing and Support Management System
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
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_CONTENT_LENGTH=1024 * 1024,      # no uploads: reject anything over 1 MB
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
app.jinja_env.globals.update(
    role_of=role_of, status_of=status_of, role_label=role_label,
    csrf_token=csrf_token, fmt_hours=fmt_hours,
    is_main_admin=is_main_admin, is_online=is_online, last_seen_text=last_seen_text,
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
    return {
        "current_year": datetime.now().year,
        "nav_user": nav_user,
        "user_types": USER_TYPES,
        "csp_nonce": g.get("csp_nonce", ""),
        "announcements": active_announcements() if profile else [],
        "tz_name": tz_label() if profile else "",
    }


# ------------------------------------------------------------------ #
#  Security: CSRF, headers (CSP), caching                            #
# ------------------------------------------------------------------ #
@app.before_request
def security_before():
    g.csp_nonce = secrets.token_urlsafe(16)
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
    return render_template(
        "error.html", code=404, title="Page not found",
        message="The page you are looking for does not exist.",
    ), 404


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
        flash("Registration is currently closed. Please contact the IT office.", "error")
        return redirect(url_for("login"))

    errors, values = {}, {}

    if request.method == "POST":
        f = request.form
        values, full_name = parse_name(f, errors)

        user_type = f.get("user_type", "").upper()
        username = clean_username(f.get("username", ""))
        email = f.get("email", "").strip().lower()
        password = f.get("password", "")
        confirm = f.get("confirm_password", "")
        questions = [f.get(f"question_{i}", "") for i in (1, 2, 3)]
        answers = [f.get(f"answer_{i}", "") for i in (1, 2, 3)]

        values.update({
            "user_type": user_type, "username": username, "email": email,
            "question_1": questions[0], "question_2": questions[1],
            "question_3": questions[2],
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
        elif not NEW_USERNAME_RE.match(username):
            errors["username"] = USERNAME_RULE

        if not email:
            errors["email"] = "Please enter your email address."
        elif not EMAIL_RE.match(email):
            errors["email"] = "Enter a valid email, e.g. name@example.com."

        if not password:
            errors["password"] = "Please create a password."
        elif password_error(password):
            errors["password"] = password_error(password)

        if not confirm:
            errors["confirm_password"] = "Please confirm your password."
        elif confirm != password:
            errors["confirm_password"] = "Passwords do not match."

        for i in (1, 2, 3):
            if questions[i - 1] not in SECURITY_QUESTIONS:
                errors[f"question_{i}"] = "Select a security question."
            problem = answer_error(answers[i - 1])
            if problem:
                errors[f"answer_{i}"] = problem
        if len(set(questions)) < 3 and not any(
            f"question_{i}" in errors for i in (1, 2, 3)
        ):
            errors["question_2"] = "Choose three different questions."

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
                        "This ID is already registered. Contact the IT "
                        "office if you think this is a mistake."
                    )
            except Exception:
                app.logger.exception("Duplicate check failed")

        if not errors:
            try:
                options = {"data": {
                    "full_name": full_name,
                    "username": username,
                    "first_name": values["first_name"],
                    "middle_initial": values["middle_initial"],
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
                    save_profile(
                        uid,
                        {"user_type": user_type, "status": STATUS_PENDING,
                         "consent_at": now_iso(),
                         "first_name": values["first_name"],
                         "middle_initial": values["middle_initial"] or None,
                         "surname": values["surname"],
                         **aff_fields},
                        base={"full_name": full_name, "username": username,
                              "email": email},
                    )
                    row = {"user_id": uid}
                    for i in (1, 2, 3):
                        row[f"question_{i}"] = questions[i - 1]
                        row[f"answer_{i}_hash"] = generate_password_hash(
                            normalize_answer(answers[i - 1])
                        )
                    get_admin_client().table("security_answers") \
                        .upsert(row).execute()
                    record_password(uid, password, "registration")
                    notify_roles(
                        [ROLE_ADMIN], "New registration waiting for approval",
                        f"{full_name} ({USER_TYPES[user_type]}) registered and "
                        f"is waiting for approval.",
                    )

                    flash(
                        "Account created. Verify your email using the link "
                        "we sent you, then wait for an admin to approve "
                        "your account.",
                        "success",
                    )
                    return redirect(url_for("login"))

            except Exception as exc:
                app.logger.exception("Registration failed")
                if "already" in str(exc).lower():
                    errors["email"] = "This email is already registered."
                else:
                    errors["form"] = (
                        "Registration failed. Please check your details "
                        "and try again."
                    )

    return render_template(
        "register.html", errors=errors, values=values,
        questions=SECURITY_QUESTIONS, year_levels=YEAR_LEVELS,
    )

# ------------------------------------------------------------------ #
#  Login  (everyone: requesters, IT staff, admin)                    #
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

        if not identifier:
            errors["identifier"] = "Please enter your username or email."
        elif "@" in identifier:
            if not EMAIL_RE.match(identifier):
                errors["identifier"] = "Enter a valid email address."
        elif not USERNAME_RE.match(identifier):
            errors["identifier"] = (
                "Usernames use letters, numbers, dots and underscores "
                "(3-30 characters)."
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
                        profile = load_profile(result.user.id)
                        if profile is None:
                            errors["form"] = (
                                "Your profile could not be found. "
                                "Please contact the administrator."
                            )
                        elif status_of(profile) != STATUS_ACTIVE:
                            errors["form"] = STATUS_MESSAGES.get(
                                status_of(profile),
                                STATUS_MESSAGES[STATUS_PENDING],
                            )
                        else:
                            rate_reset(rl_key)
                            wanted = session.get("next")
                            start_session(result.user, result.session, profile)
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
                            return redirect(safe_next(wanted, url_for("dashboard")))
            except Exception as exc:
                app.logger.exception("Login failed")
                rate_hit(rl_key)
                if "not confirmed" in str(exc).lower():
                    errors["form"] = (
                        "Please verify your email first. Check your inbox "
                        "for the confirmation link."
                    )
                else:
                    errors["form"] = "Invalid username/email or password."

    return render_template("login.html", errors=errors, values=values)

# ------------------------------------------------------------------ #
#  Forgot password: choose email link OR security questions          #
# ------------------------------------------------------------------ #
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
        identifier = request.form.get("identifier", "").strip()
        values = {"identifier": identifier}

        if not identifier:
            errors["identifier"] = "Please enter your username or email."
        elif "@" in identifier and not EMAIL_RE.match(identifier):
            errors["identifier"] = "Enter a valid email address."
        elif "@" not in identifier and not USERNAME_RE.match(identifier):
            errors["identifier"] = "Enter a valid username."
        elif not admin_available():
            errors["form"] = "Password recovery is not configured yet."

        rl_key = f"recover:{request.remote_addr}"
        if not errors and rate_blocked(rl_key, 10, 600):
            errors["form"] = "Too many attempts. Please wait a few minutes."
        if not errors:
            rate_hit(rl_key)
            try:
                user = find_user(identifier)
                if user:
                    session["reset"] = {
                        "user_id": user["user_id"],
                        "masked_email": mask_email(user.get("email")),
                        "stage": "method",
                        "attempts": 0,
                        "exp": time.time() + RECOVERY_WINDOW_SECONDS,
                    }
                    return redirect(url_for("forgot_method"))
                errors["form"] = (
                    "We couldn't find an account with that username or email."
                )
            except Exception:
                app.logger.exception("Recovery lookup failed")
                errors["form"] = "Something went wrong. Please try again."

    return render_template(
        "forgot_password.html", step="identify", errors=errors, values=values
    )

@app.route("/forgot-password/method", methods=["GET", "POST"])
def forgot_method():
    state = get_reset("method", "emailed", "questions")
    if not state:
        return restart_recovery()

    try:
        has_questions = fetch_security_row(state["user_id"]) is not None
    except Exception:
        app.logger.exception("Security question lookup failed")
        has_questions = False

    errors = {}

    if request.method == "POST":
        method = request.form.get("method", "")

        if method == "questions":
            if not has_questions:
                errors["form"] = (
                    "This account has no security questions. Use the email "
                    "link, or ask the administrator to reset your password."
                )
            else:
                state.update(stage="questions", attempts=0,
                             exp=time.time() + RECOVERY_WINDOW_SECONDS)
                session["reset"] = state
                return redirect(url_for("forgot_verify"))

        elif method == "email":
            try:
                profile = load_profile(state["user_id"])
                if not profile or not profile.get("email"):
                    errors["form"] = "No email address is on file for this account."
                else:
                    token = create_reset_token(state["user_id"])
                    if token is None:
                        errors["form"] = (
                            "Too many reset emails were requested. Please "
                            "wait an hour, or use your security questions."
                        )
                    else:
                        result = mailer.send_reset_link(
                            profile["email"],
                            profile.get("full_name") or profile.get("username") or "there",
                            app_url("reset_with_token", token=token),
                            RESET_TOKEN_MINUTES, allow_console=app.debug,
                        )
                        if result == "failed":
                            errors["form"] = (
                                "We couldn't send the email right now. "
                                "Try again later, or use your security questions."
                            )
                        else:
                            state.update(stage="emailed",
                                         exp=time.time() + RECOVERY_WINDOW_SECONDS)
                            session["reset"] = state
                            return redirect(url_for("forgot_sent"))
            except EmailLinkError:
                errors["form"] = (
                    "Email links are not set up on this server yet "
                    "(APP_BASE_URL is missing). Use your security "
                    "questions, or contact the administrator."
                )
            except Exception:
                app.logger.exception("Reset email failed")
                errors["form"] = "Something went wrong. Please try again."
        else:
            errors["form"] = "Please choose a recovery method."

    return render_template(
        "forgot_password.html", step="method", errors=errors, values={},
        masked_email=state["masked_email"], has_questions=has_questions,
        minutes=RESET_TOKEN_MINUTES,
    )

@app.route("/forgot-password/sent")
def forgot_sent():
    state = get_reset("emailed")
    if not state:
        return restart_recovery()
    try:
        has_questions = fetch_security_row(state["user_id"]) is not None
    except Exception:
        has_questions = False
    return render_template(
        "forgot_password.html", step="sent", errors={}, values={},
        masked_email=state["masked_email"], has_questions=has_questions,
        minutes=RESET_TOKEN_MINUTES,
    )

@app.route("/forgot-password/verify", methods=["GET", "POST"])
def forgot_verify():
    state = get_reset("questions")
    if not state:
        return restart_recovery()

    try:
        row = fetch_security_row(state["user_id"])
    except Exception:
        app.logger.exception("Security question lookup failed")
        row = None
    if not row:
        session.pop("reset", None)
        flash("Recovery questions are unavailable for this account.", "error")
        return redirect(url_for("forgot_password"))

    question_list = [
        SECURITY_QUESTIONS.get(row[f"question_{i}"], "Security question")
        for i in (1, 2, 3)
    ]
    errors = {}

    if request.method == "POST":
        answers = [request.form.get(f"answer_{i}", "") for i in (1, 2, 3)]
        for i in (1, 2, 3):
            problem = answer_error(answers[i - 1], "Please answer this question.")
            if problem:
                errors[f"answer_{i}"] = problem

        if not errors:
            matches = [
                check_password_hash(
                    row[f"answer_{i}_hash"], normalize_answer(answers[i - 1])
                )
                for i in (1, 2, 3)
            ]
            if all(matches):
                state.update(stage="reset", exp=time.time() + RECOVERY_WINDOW_SECONDS)
                session["reset"] = state
                return redirect(url_for("forgot_reset"))

            state["attempts"] += 1
            if state["attempts"] >= MAX_RECOVERY_ATTEMPTS:
                session.pop("reset", None)
                flash("Too many incorrect attempts. Please start over.", "error")
                return redirect(url_for("forgot_password"))
            session["reset"] = state
            left = MAX_RECOVERY_ATTEMPTS - state["attempts"]
            errors["form"] = (
                f"One or more answers are incorrect. "
                f"{left} attempt{'s' if left != 1 else ''} remaining."
            )

    return render_template(
        "forgot_password.html", step="verify", errors=errors, values={},
        question_list=question_list,
    )

@app.route("/forgot-password/reset", methods=["GET", "POST"])
def forgot_reset():
    """New password after the security questions were answered correctly."""
    state = get_reset("reset")
    if not state:
        return restart_recovery()

    errors = {}

    if request.method == "POST":
        password = validate_new_password(request.form, errors)
        if not errors:
            error, emailed = change_password(
                state["user_id"], password, "security_questions"
            )
            if error:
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
#  Dashboard (different for requester, IT staff and admin)           #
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
                         .eq("assigned_staff_id", uid).in_("status", ["ASSIGNED", "IN PROGRESS", "ON HOLD"])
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
                since = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
                raw = cache_set("dash:admin", tuple(run_parallel(
                    lambda: fetch_users(),
                    lambda: (db.table("ticket_details")
                             .select("status, is_overdue, assigned_staff_id, resolved_at")
                             .limit(5000).execute()).data or [],
                    lambda: (db.table("ticket_details").select(TICKET_COLS)
                             .order("created_at", desc=True).limit(6).execute()).data or [],
                    lambda: hotspots(db),
                    lambda: (db.table("ticket_details").select("created_at")
                             .gte("created_at", since).limit(5000).execute()).data or [],
                )))
            users, tickets, recent, hot, created = raw
            week_ago = datetime.now(tz) - timedelta(days=7)

            def resolved_recently(row):
                ts = parse_ts(row.get("resolved_at"))
                return bool(ts and ts >= week_ago)

            ctx["stats"] = {
                "pending": sum(1 for u in users if status_of(u) == STATUS_PENDING),
                "active": sum(1 for u in users if status_of(u) == STATUS_ACTIVE),
                "staff": sum(1 for u in users if role_of(u) == ROLE_STAFF and status_of(u) == STATUS_ACTIVE),
                "total": len(users),
                "tickets": len(tickets),
                "open": sum(1 for t in tickets if t["status"] in ACTIVE_STATUSES),
                "unassigned": sum(1 for t in tickets if t["status"] == "OPEN" and not t["assigned_staff_id"]),
                "overdue": sum(1 for t in tickets if t.get("is_overdue")),
                "resolved_week": sum(1 for t in tickets if resolved_recently(t)),
                # on duty = switched on duty, signed in right now, and the office is open
                "on_duty": sum(1 for u in users if role_of(u) == ROLE_STAFF
                               and status_of(u) == STATUS_ACTIVE and u.get("is_available", True)
                               and is_online(u)) if is_open_at() else 0,
            }
            ctx["pending"] = [u for u in users if status_of(u) == STATUS_PENDING][:5]
            ctx["recent"] = recent
            ctx["hotspots"] = hot
            per_day = {}
            for r in created:
                ts = parse_ts(r["created_at"])
                if ts:
                    day = ts.astimezone(tz).date()
                    per_day[day] = per_day.get(day, 0) + 1
            today = datetime.now(tz).date()
            ctx["trend"] = [((today - timedelta(days=i)).strftime("%b %d").replace(" 0", " "),
                             per_day.get(today - timedelta(days=i), 0)) for i in range(13, -1, -1)]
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
                                 "unassigned": 0, "overdue": 0, "resolved_week": 0, "on_duty": 0})
        ctx.setdefault("pending", [])
        ctx.setdefault("trend", [])

    return render_template("dashboard.html", **ctx)


# ------------------------------------------------------------------ #
#  Logout                                                            #
# ------------------------------------------------------------------ #
@app.route("/logout", methods=["POST"])
def logout():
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
        maybe_assign_waiting()
    return jsonify(ok=True)


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/email-confirmed")
def email_confirmed():
    """Where the confirmation email sends people. The page itself shows the result."""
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
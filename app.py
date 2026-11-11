"""HelpDesk+  |  IT Help Desk Ticketing and Support Management System
Marikina Polytechnic College

Account workflow
  Student / Faculty / Staff : register -> verify email -> PENDING -> admin approves -> log in
  IT Staff                  : created by the admin (role STAFF) -> log in
  Admin                     : created manually -> manages the system
"""
import hashlib
import os
import re
import secrets
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from functools import wraps

from dotenv import load_dotenv
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, g, abort
)
from supabase import create_client
from werkzeug.security import generate_password_hash, check_password_hash

import mailer

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv(
    "FLASK_SECRET_KEY",
    "local-development-key-change-before-deployment"
)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY")

# ------------------------------------------------------------------ #
#  Constants                                                         #
# ------------------------------------------------------------------ #
ROLE_ADMIN, ROLE_STAFF, ROLE_REQUESTER = "ADMIN", "STAFF", "REQUESTER"
STATUS_PENDING, STATUS_ACTIVE = "PENDING", "ACTIVE"
STATUS_REJECTED, STATUS_DISABLED = "REJECTED", "DISABLED"

USER_TYPES = {"STUDENT": "Student", "FACULTY": "Faculty", "STAFF": "Staff"}

STATUS_MESSAGES = {
    STATUS_PENDING: (
        "Your account is waiting for admin approval. "
        "You can log in once it has been approved."
    ),
    STATUS_REJECTED: (
        "Your registration was not approved. "
        "Please contact the IT office for help."
    ),
    STATUS_DISABLED: (
        "This account has been disabled. "
        "Please contact the administrator."
    ),
}

SECURITY_QUESTIONS = {
    "first_pet": "What was the name of your first pet?",
    "birth_city": "In what city were you born?",
    "elem_school": "What was the name of your elementary school?",
    "childhood_friend": "What is the name of your childhood best friend?",
    "mother_maiden": "What is your mother's maiden name?",
    "favorite_teacher": "Who was your favorite teacher?",
    "first_phone": "What was the brand of your first mobile phone?",
    "street": "What street did you grow up on?",
}

PROFILE_COLUMNS = (
    "user_id, full_name, username, email, role, status, user_type, "
    "id_number, department, year_level"
)
YEAR_LEVELS = {
    "1": "1st Year", "2": "2nd Year", "3": "3rd Year",
    "4": "4th Year", "5": "5th Year or higher",
}
ID_RE = re.compile(r"^[A-Za-z0-9-]{3,20}$")
DEPT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 &.,'()/\-]{1,79}$")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{3,30}$")          # lenient: used when logging in
NEW_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._]{2,29}$")  # strict: new accounts
USERNAME_RULE = (
    "3-30 characters. Start with a letter; use letters, numbers, "
    "dots and underscores only."
)
SMALL_WORDS = {"of", "in", "and", "the", "for", "at", "on", "to", "a", "an", "&"}
# Words made of letters (optionally ending with a period), joined by one
# space, hyphen or apostrophe. Example: "Ma. Cristina", "Dela Cruz", "O'Brien".
NAME_RE = re.compile(r"^[^\W\d_]+\.?(?:[ '\-][^\W\d_]+\.?)*$")
MAX_RECOVERY_ATTEMPTS = 5
RECOVERY_WINDOW_SECONDS = 15 * 60
RESET_TOKEN_MINUTES = 30        # email reset link lifetime
RESET_EMAILS_PER_HOUR = 3       # per account
PASSWORD_HISTORY_CHECK = 5      # block reuse of the last 5 passwords
PH_TZ = timezone(timedelta(hours=8))  # Philippine Time


# ------------------------------------------------------------------ #
#  Validation helpers                                                #
# ------------------------------------------------------------------ #
def clean_username(value):
    """Keep the capitals the user typed, but always start with a capital."""
    value = value.strip()
    return value[:1].upper() + value[1:]


def title_phrase(value):
    """Capitalise each word of a course / department / office name.
    Small words (of, in, and, the...) stay lowercase; typed acronyms are kept."""
    out = []
    for i, word in enumerate(value.split()):
        if i > 0 and word.lower() in SMALL_WORDS:
            out.append(word.lower())
        else:
            out.append(re.sub(
                r"(^|[/(\-])([a-z])",
                lambda m: m.group(1) + m.group(2).upper(), word,
            ))
    return " ".join(out)


def _fix_word(word):
    if word.islower() or word.isupper():
        word = word.lower()
        return re.sub(
            r"(^|')([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), word
        )
    return word[:1].upper() + word[1:]  # keep mixed case such as McDonald


def title_name(value):
    words = value.split()
    return " ".join(
        "-".join(_fix_word(p) for p in w.split("-")) for w in words
    )


def clean_name(value):
    value = unicodedata.normalize("NFC", value).replace("\u2019", "'")
    return title_name(value)


def parse_name(form, errors):
    """Validate first name, middle initial and surname.
    Returns (values, full_name)."""
    first = clean_name(form.get("first_name", ""))
    surname = clean_name(form.get("surname", ""))
    no_middle = form.get("no_middle") == "on"
    mi = "" if no_middle else form.get("middle_initial", "").strip().rstrip(".").upper()

    for key, label, val in (
        ("first_name", "first name", first),
        ("surname", "surname", surname),
    ):
        if not val:
            errors[key] = f"Please enter your {label}."
        elif len(val) < 2:
            errors[key] = "Enter at least 2 letters."
        elif len(val) > 40 or not NAME_RE.match(val):
            errors[key] = (
                "Use letters only. Single spaces, hyphens, apostrophes "
                "and periods are allowed between words."
            )

    if not no_middle:
        if not mi:
            errors["middle_initial"] = (
                "Enter your middle initial, or tick the box below."
            )
        elif not (len(mi) == 1 and mi.isalpha()):
            errors["middle_initial"] = "Use a single letter."

    values = {
        "first_name": first, "middle_initial": mi,
        "surname": surname, "no_middle": no_middle,
    }
    full_name = f"{first} {mi}. {surname}" if mi else f"{first} {surname}"
    return values, full_name


def parse_affiliation(form, user_type, errors):
    """Validate the details that depend on the user type.
    Students: student number, program, year level.
    Faculty / Staff: employee ID, college/department or office/unit.
    Returns (values_for_the_form, fields_to_save)."""
    vals = {
        "student_number": form.get("student_number", "").strip().upper(),
        "program": title_phrase(form.get("program", "")),
        "year_level": form.get("year_level", "").strip(),
        "employee_id": form.get("employee_id", "").strip().upper(),
        "department": title_phrase(form.get("department", "")),
    }
    fields = {}

    def check_id(key, label):
        if not vals[key]:
            errors[key] = f"Please enter your {label}."
        elif not ID_RE.match(vals[key]):
            errors[key] = "3-20 characters: letters, numbers and hyphens only."

    def check_text(key, label):
        if not vals[key]:
            errors[key] = f"Please enter your {label}."
        elif not DEPT_RE.match(vals[key]):
            errors[key] = "Use letters, numbers and basic punctuation (2-80 characters)."

    if user_type == "STUDENT":
        check_id("student_number", "student number")
        check_text("program", "program or course")
        if vals["year_level"] not in YEAR_LEVELS:
            errors["year_level"] = "Select your year level."
        fields = {
            "id_number": vals["student_number"],
            "department": vals["program"],
            "year_level": YEAR_LEVELS.get(vals["year_level"]),
        }
    elif user_type in ("FACULTY", "STAFF"):
        check_id("employee_id", "employee ID")
        check_text(
            "department",
            "college or department" if user_type == "FACULTY" else "office or unit",
        )
        fields = {
            "id_number": vals["employee_id"],
            "department": vals["department"],
            "year_level": None,
        }
    return vals, fields


def password_error(pw):
    ok = (
        8 <= len(pw) <= 64
        and re.search(r"[A-Z]", pw)
        and re.search(r"[a-z]", pw)
        and re.search(r"[0-9]", pw)
        and re.search(r"[^A-Za-z0-9\s]", pw)
    )
    return "" if ok else "Password does not meet all the requirements."


def normalize_answer(value):
    return " ".join(value.lower().split())


# ------------------------------------------------------------------ #
#  Supabase helpers                                                  #
# ------------------------------------------------------------------ #
def get_supabase():
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError("Missing SUPABASE_URL or SUPABASE_KEY in .env")
    return create_client(SUPABASE_URL, SUPABASE_KEY)


def admin_available():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_KEY)


def get_admin_client():
    """Server-side client that bypasses RLS. Never expose this key."""
    if not admin_available():
        raise RuntimeError("Missing SUPABASE_SERVICE_KEY in .env")
    return create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)


def load_profile(user_id):
    try:
        result = (
            get_admin_client().table("users")
            .select(PROFILE_COLUMNS)
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
        return result.data[0] if result.data else None
    except Exception:
        app.logger.exception("Profile lookup failed")
        return None


def role_of(profile):
    role = (profile.get("role") or "").strip().upper()
    if role == ROLE_ADMIN:
        return ROLE_ADMIN
    if role == ROLE_STAFF:
        return ROLE_STAFF
    return ROLE_REQUESTER


def status_of(profile):
    return (profile.get("status") or STATUS_PENDING).strip().upper()


def role_label(profile):
    role = role_of(profile)
    if role == ROLE_ADMIN:
        return "Admin"
    if role == ROLE_STAFF:
        return "IT Staff"
    return USER_TYPES.get((profile.get("user_type") or "").upper(), "Requester")


app.jinja_env.globals.update(
    role_of=role_of, status_of=status_of, role_label=role_label
)


def find_user(identifier):
    """Exact (case-insensitive) match on username or email."""
    column = "email" if "@" in identifier else "username"
    result = (
        get_admin_client().table("users")
        .select("user_id, username, email")
        .ilike(column, identifier)
        .limit(25)
        .execute()
    )
    wanted = identifier.lower()
    for row in result.data or []:
        if (row.get(column) or "").lower() == wanted:
            return row
    return None


def find_by_id_number(id_number):
    result = (
        get_admin_client().table("users")
        .select("user_id, id_number")
        .eq("id_number", id_number)
        .limit(1)
        .execute()
    )
    for row in result.data or []:
        if (row.get("id_number") or "").upper() == id_number.upper():
            return row
    return None


def save_profile(user_id, fields, base=None):
    """Update the users row (created by your Supabase trigger); insert it
    if the trigger has not created it."""
    admin = get_admin_client()
    result = admin.table("users").update(fields).eq("user_id", user_id).execute()
    if not result.data:
        admin.table("users").insert(
            {"user_id": user_id, **(base or {}), **fields}
        ).execute()


def fetch_users(limit=500):
    result = (
        get_admin_client().table("users")
        .select(PROFILE_COLUMNS + ", created_at")
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    return result.data or []


def fetch_security_row(user_id):
    result = (
        get_admin_client().table("security_answers")
        .select("*")
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )
    return result.data[0] if result.data else None


# ------------------------------------------------------------------ #
#  Session, CSRF, cache control, access control                      #
# ------------------------------------------------------------------ #
def start_session(user, sb_session, profile):
    session.clear()
    session.permanent = True
    session.update(
        access_token=sb_session.access_token,
        refresh_token=sb_session.refresh_token,
        user_id=user.id,
        email=user.email,
        username=profile.get("username") or (user.email or "").split("@")[0],
        full_name=profile.get("full_name") or "",
        role=role_of(profile),
    )


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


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
        }
    return {
        "current_year": datetime.now().year,
        "nav_user": nav_user,
        "user_types": USER_TYPES,
    }


@app.before_request
def verify_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf_token", "")
        expected = session.get("_csrf", "")
        if not expected or not secrets.compare_digest(sent, expected):
            flash("Your session expired. Please try again.", "error")
            return redirect(url_for("home"))


@app.after_request
def no_store(response):
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("access_token"):
            flash("Please log in first.", "error")
            return redirect(url_for("login"))

        # Re-check on every request so an admin disabling an account
        # takes effect immediately.
        profile = load_profile(session.get("user_id"))
        if profile is None:
            session.clear()
            flash("We couldn't verify your account. Please log in again.", "error")
            return redirect(url_for("login"))
        status = status_of(profile)
        if status != STATUS_ACTIVE:
            session.clear()
            flash(STATUS_MESSAGES.get(status, STATUS_MESSAGES[STATUS_PENDING]), "error")
            return redirect(url_for("login"))

        g.profile = profile
        session["role"] = role_of(profile)
        return view(*args, **kwargs)
    return wrapper


def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def inner(*args, **kwargs):
            if role_of(g.profile) not in roles:
                abort(403)
            return view(*args, **kwargs)
        return login_required(inner)
    return decorator


def safe_next(target, fallback):
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return fallback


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


# ------------------------------------------------------------------ #
#  Public pages                                                      #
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
            if len(normalize_answer(answers[i - 1])) < 2:
                errors[f"answer_{i}"] = "Please provide an answer."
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
                result = get_supabase().auth.sign_up({
                    "email": email,
                    "password": password,
                    "options": {"data": {
                        "full_name": full_name,
                        "username": username,
                        "first_name": values["first_name"],
                        "middle_initial": values["middle_initial"],
                        "surname": values["surname"],
                        "user_type": user_type,
                    }},
                })

                if result.user is None or result.user.identities == []:
                    errors["email"] = "This email is already registered."
                else:
                    uid = result.user.id
                    # New accounts always start as PENDING until approved.
                    save_profile(
                        uid,
                        {"user_type": user_type, "status": STATUS_PENDING,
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
                            start_session(result.user, result.session, profile)
                            flash(
                                f"Welcome back, "
                                f"{profile.get('full_name') or profile.get('username')}!",
                                "success",
                            )
                            return redirect(url_for("dashboard"))
            except Exception as exc:
                app.logger.exception("Login failed")
                if "not confirmed" in str(exc).lower():
                    errors["form"] = (
                        "Please verify your email first. Check your inbox "
                        "for the confirmation link."
                    )
                else:
                    errors["form"] = "Invalid username/email or password."

    return render_template("login.html", errors=errors, values=values)


# ------------------------------------------------------------------ #
#  Password helpers: history (hashed), reset tokens, notifications   #
# ------------------------------------------------------------------ #
METHOD_LABELS = {
    "email_link": "a reset link sent to your email",
    "security_questions": "your security questions",
}


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def mask_email(email):
    name, _, domain = (email or "").partition("@")
    return f"{name[:1]}***@{domain}" if domain else "your email"


def app_url(endpoint, **values):
    """Absolute URL for emails. Set APP_BASE_URL when the site is deployed."""
    base = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    if base:
        return base + url_for(endpoint, **values)
    return url_for(endpoint, _external=True, **values)


def record_password(user_id, password, source):
    """Store a HASH of the password in public.password_history."""
    try:
        get_admin_client().table("password_history").insert({
            "user_id": user_id,
            "password_hash": generate_password_hash(password),
            "changed_via": source,
        }).execute()
    except Exception:
        app.logger.exception("Could not record password history")


def password_reused(user_id, password):
    try:
        rows = (
            get_admin_client().table("password_history")
            .select("password_hash")
            .eq("user_id", user_id)
            .order("changed_at", desc=True)
            .limit(PASSWORD_HISTORY_CHECK)
            .execute()
        ).data or []
    except Exception:
        app.logger.exception("Password history lookup failed")
        return False
    return any(check_password_hash(r["password_hash"], password) for r in rows)


def change_password(user_id, new_password, source):
    """Set a new password, record its hash, and email a notice.
    Returns (error_message, emailed). error_message is '' on success."""
    if password_reused(user_id, new_password):
        return "You used this password recently. Please choose a new one.", False
    try:
        get_admin_client().auth.admin.update_user_by_id(
            user_id, {"password": new_password}
        )
    except Exception as exc:
        app.logger.exception("Password update failed")
        if "different" in str(exc).lower():
            return "Please choose a password different from your current one.", False
        return "Could not update the password. Please try again.", False

    record_password(user_id, new_password, source)

    emailed = False
    profile = load_profile(user_id)
    if profile and profile.get("email"):
        when = datetime.now(PH_TZ).strftime("%B %d, %Y at %I:%M %p") + " (PHT)"
        result = mailer.send_password_changed(
            profile["email"],
            profile.get("full_name") or profile.get("username") or "there",
            when, METHOD_LABELS.get(source, source),
            app_url("forgot_password"), allow_console=app.debug,
        )
        emailed = result in ("sent", "console")
    return "", emailed


def create_reset_token(user_id):
    """Returns a new token, or None when the hourly limit is reached."""
    admin = get_admin_client()
    now = datetime.now(timezone.utc)
    recent = (
        admin.table("password_reset_tokens").select("id")
        .eq("user_id", user_id)
        .gte("created_at", (now - timedelta(hours=1)).isoformat())
        .execute()
    ).data or []
    if len(recent) >= RESET_EMAILS_PER_HOUR:
        return None

    # Only the newest link works.
    admin.table("password_reset_tokens").update({"used_at": now.isoformat()}) \
        .eq("user_id", user_id).is_("used_at", "null").execute()

    token = secrets.token_urlsafe(32)
    admin.table("password_reset_tokens").insert({
        "user_id": user_id,
        "token_hash": hash_token(token),
        "expires_at": (now + timedelta(minutes=RESET_TOKEN_MINUTES)).isoformat(),
    }).execute()
    return token


def find_valid_token(token):
    now = datetime.now(timezone.utc).isoformat()
    result = (
        get_admin_client().table("password_reset_tokens")
        .select("id, user_id")
        .eq("token_hash", hash_token(token))
        .is_("used_at", "null")
        .gt("expires_at", now)
        .limit(1)
        .execute()
    )
    return result.data[0] if result.data else None


def burn_tokens(user_id):
    get_admin_client().table("password_reset_tokens") \
        .update({"used_at": datetime.now(timezone.utc).isoformat()}) \
        .eq("user_id", user_id).is_("used_at", "null").execute()


def validate_new_password(form, errors):
    password = form.get("password", "")
    confirm = form.get("confirm_password", "")
    if not password:
        errors["password"] = "Please enter a new password."
    elif password_error(password):
        errors["password"] = password_error(password)
    if not confirm:
        errors["confirm_password"] = "Please confirm your new password."
    elif confirm != password:
        errors["confirm_password"] = "Passwords do not match."
    return password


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

        if not errors:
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
            if not normalize_answer(answers[i - 1]):
                errors[f"answer_{i}"] = "Please answer this question."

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
#  Dashboard (content depends on role)                               #
# ------------------------------------------------------------------ #
@app.route("/dashboard")
@login_required
def dashboard():
    profile = g.profile
    role = role_of(profile)
    parts = (profile.get("full_name") or profile.get("username") or "User").split()
    ctx = {"profile": profile, "first_name": parts[0]}

    if role == ROLE_ADMIN:
        try:
            users = fetch_users()
        except Exception:
            app.logger.exception("User list failed")
            users = []
            flash("Could not load the user list.", "error")

        def count(pred):
            return sum(1 for u in users if pred(u))

        ctx["stats"] = {
            "pending": count(lambda u: status_of(u) == STATUS_PENDING),
            "active": count(lambda u: status_of(u) == STATUS_ACTIVE),
            "staff": count(lambda u: role_of(u) == ROLE_STAFF),
            "total": len(users),
        }
        ctx["pending"] = [u for u in users if status_of(u) == STATUS_PENDING][:5]

    return render_template("dashboard.html", **ctx)


# ------------------------------------------------------------------ #
#  Admin: manage users, approve accounts, create IT Staff            #
# ------------------------------------------------------------------ #
@app.route("/admin/users")
@role_required(ROLE_ADMIN)
def admin_users():
    status = request.args.get("status", "ALL").upper()
    q = re.sub(r"[^\w .@-]", "", request.args.get("q", "")).strip()

    try:
        everyone = fetch_users()
    except Exception:
        app.logger.exception("User list failed")
        everyone = []
        flash("Could not load the user list.", "error")

    counts = {"ALL": len(everyone)}
    for s in (STATUS_PENDING, STATUS_ACTIVE, STATUS_REJECTED, STATUS_DISABLED):
        counts[s] = sum(1 for u in everyone if status_of(u) == s)

    users = everyone
    if status in counts and status != "ALL":
        users = [u for u in users if status_of(u) == status]
    if q:
        needle = q.lower()
        users = [
            u for u in users
            if needle in (u.get("full_name") or "").lower()
            or needle in (u.get("username") or "").lower()
            or needle in (u.get("email") or "").lower()
        ]

    return render_template(
        "admin_users.html", users=users, counts=counts, status=status, q=q
    )


@app.route("/admin/users/<user_id>/status", methods=["POST"])
@role_required(ROLE_ADMIN)
def admin_set_status(user_id):
    new_status = request.form.get("status", "").upper()
    target = safe_next(request.form.get("next"), url_for("admin_users"))

    if new_status not in (STATUS_ACTIVE, STATUS_REJECTED, STATUS_DISABLED):
        flash("Invalid status.", "error")
    elif user_id == session.get("user_id"):
        flash("You can't change the status of your own account.", "error")
    else:
        try:
            get_admin_client().table("users") \
                .update({"status": new_status}).eq("user_id", user_id).execute()
            flash(
                {
                    STATUS_ACTIVE: "Account approved. The user can now log in.",
                    STATUS_REJECTED: "Registration rejected.",
                    STATUS_DISABLED: "Account disabled.",
                }[new_status],
                "success",
            )
        except Exception:
            app.logger.exception("Status update failed")
            flash("Could not update the account. Please try again.", "error")

    return redirect(target)


@app.route("/admin/staff/new", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def admin_staff_new():
    errors, values = {}, {}

    if request.method == "POST":
        f = request.form
        values, full_name = parse_name(f, errors)
        username = clean_username(f.get("username", ""))
        email = f.get("email", "").strip().lower()
        password = f.get("password", "")
        values.update({"username": username, "email": email})

        if not username:
            errors["username"] = "Please enter a username."
        elif not NEW_USERNAME_RE.match(username):
            errors["username"] = USERNAME_RULE
        if not email:
            errors["email"] = "Please enter an email address."
        elif not EMAIL_RE.match(email):
            errors["email"] = "Enter a valid email, e.g. name@example.com."
        if not password:
            errors["password"] = "Please set a temporary password."
        elif password_error(password):
            errors["password"] = password_error(password)

        if not errors:
            try:
                if find_user(username):
                    errors["username"] = "That username is already taken."
                if find_user(email):
                    errors["email"] = "This email is already registered."
            except Exception:
                app.logger.exception("Duplicate check failed")

        if not errors:
            uid = None
            try:
                admin = get_admin_client()
                created = admin.auth.admin.create_user({
                    "email": email,
                    "password": password,
                    "email_confirm": True,  # no verification or approval needed
                    "user_metadata": {
                        "full_name": full_name, "username": username,
                    },
                })
                uid = created.user.id
                save_profile(
                    uid,
                    {"role": ROLE_STAFF, "status": STATUS_ACTIVE,
                     "user_type": "IT_STAFF"},
                    base={"full_name": full_name, "username": username,
                          "email": email},
                )
                record_password(uid, password, "admin_created")
                flash(
                    f"IT Staff account created for {full_name}. They can log "
                    f"in now with username \"{username}\" and the temporary "
                    f"password you set.",
                    "success",
                )
                return redirect(url_for("admin_users"))
            except Exception:
                app.logger.exception("Staff creation failed")
                if uid:  # roll back the half-created login
                    try:
                        get_admin_client().auth.admin.delete_user(uid)
                    except Exception:
                        app.logger.exception("Rollback failed")
                errors["form"] = (
                    "Could not create the account. Check that the email "
                    "is new and that the role value is allowed in your "
                    "database."
                )

    return render_template("admin_staff_new.html", errors=errors, values=values)


# ------------------------------------------------------------------ #
#  Logout                                                            #
# ------------------------------------------------------------------ #
@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have logged out.", "success")
    return redirect(url_for("home"))


if __name__ == "__main__":
    app.run(debug=True)

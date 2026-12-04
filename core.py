"""HelpDesk+ shared helpers (database access, validation, security, notifications).

Everything that more than one part of the program needs lives here, so the
route files (app.py, tickets.py, account.py, admin.py) stay short and readable.
"""
import hashlib
import hmac
import uuid
import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import unicodedata
from datetime import datetime, timedelta, timezone
from functools import wraps

from dotenv import load_dotenv
from flask import (
    abort, current_app, flash, g, redirect, request, session, url_for
)
from werkzeug.exceptions import HTTPException
from supabase import create_client
from werkzeug.security import generate_password_hash, check_password_hash

import mailer

try:                                   # Python 3.9+. On Windows also: pip install tzdata
    from zoneinfo import ZoneInfo
except ImportError:                    # pragma: no cover
    ZoneInfo = None

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")

SUPABASE_KEY = os.getenv("SUPABASE_KEY")

SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY")

# ------------------------------------------------------------------ #
#  Constants                                                         #
# ------------------------------------------------------------------ #
ROLE_ADMIN, ROLE_STAFF, ROLE_REQUESTER = "ADMIN", "STAFF", "REQUESTER"

STATUS_PENDING, STATUS_ACTIVE = "PENDING", "ACTIVE"

STATUS_REJECTED, STATUS_DISABLED = "REJECTED", "DISABLED"
STATUS_DELETED = "DELETED"

USER_TYPES = {"STUDENT": "Student", "FACULTY": "Faculty", "STAFF": "Staff"}

STATUS_MESSAGES = {
    STATUS_DELETED: "This account no longer exists.",
    STATUS_PENDING: (
        "Your email is confirmed. Your account is now waiting for an administrator to "
        "approve or reject it. We will email you the result, then you can log in."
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

PROFILE_COLUMNS = (
    "user_id, full_name, first_name, middle_name, surname, username, email, "
    "role, status, user_type, id_number, department, year_level, "
    "created_at, last_login_at, is_available, consent_at, deleted_at, deleted_via, previous_status, session_version, last_seen_at, "
    "email_confirmed_at, admin_notified_at"
)

YEAR_LEVELS = {
    "1": "1st Year", "2": "2nd Year", "3": "3rd Year",
    "4": "4th Year", "5": "5th Year or higher",
}

ID_RE = re.compile(r"^[A-Za-z0-9-]{3,20}$")

DEPT_RE = re.compile(r"^(?=.{2,80}$)[^\W\d_]+(?: [^\W\d_]+)*$")

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")

USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{2,30}$")          # lenient: used when logging in

NEW_USERNAME_RE = re.compile(r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9._]{0,28}[A-Za-z0-9_]")
GMAIL_RE = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)*(?:\+[a-z0-9_.+\-]+)?@gmail\.com", re.IGNORECASE | re.ASCII)
USERNAME_RULE = (
    "Use 2-30 letters, numbers, underscores or periods. "
    "Periods cannot be consecutive or appear first or last."
)

SMALL_WORDS = {"of", "in", "and", "the", "for", "at", "on", "to", "a", "an", "&"}

# Words made of letters (optionally ending with a period), joined by one
# space, hyphen or apostrophe. Example: "Ma. Cristina", "Dela Cruz", "O'Brien".
NAME_RE = re.compile(r"^[^\W\d_]+\.?(?:[ '\-][^\W\d_]+\.?)*$")

MAX_RECOVERY_ATTEMPTS = 5

RESET_TOKEN_MINUTES = 30        # email reset link lifetime

RESET_EMAILS_PER_HOUR = 3       # per account

PASSWORD_HISTORY_CHECK = 5      # block reuse of the last 5 passwords

PH_TZ = timezone(timedelta(hours=8))  # Philippine Time

# ------------------------------------------------------------------ #
#  Validation helpers                                                #
# ------------------------------------------------------------------ #
def clean_username(value):
    return value.strip()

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

def looks_random_name(value):
    """Reject obvious repeated letters and long consonant runs."""
    latin = "".join(
        char for char in unicodedata.normalize("NFKD", value.casefold())
        if not unicodedata.combining(char)
    )
    return any(
        re.search(r"([a-z])\1{3,}", word)
        or re.search(r"([a-z]{2,4})\1\1|asdf|qwert|zxcv|hjkl|qwer", word)
        or (len(word) >= 4 and not re.search("[aeiouy]", word))
        or (len(word) >= 10 and re.search(r"[bcdfghjklmnpqrstvwxyz]{4,}", word))
        for word in re.findall(r"[a-z]+", latin)
    )

def parse_name(form, errors, *, new_account=False):
    """Validate first name, middle name and surname.
    Returns (values, full_name)."""
    first = clean_name(form.get("first_name", ""))
    surname = clean_name(form.get("surname", ""))
    no_middle = form.get("no_middle") == "on"
    middle = "" if no_middle else clean_name(form.get("middle_name", ""))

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

        elif looks_random_name(val):
            errors[key] = f"Please enter your actual {label}."

    if not no_middle:
        if not middle:
            errors["middle_name"] = "Enter your middle name, or tick the box below."
        elif (len(middle) > 40 or not NAME_RE.fullmatch(middle) or looks_random_name(middle)
              or (new_account and len(middle.rstrip(".")) < 2)):
            errors["middle_name"] = "Enter a valid middle name (up to 40 characters)."

    values = {
        "first_name": first, "middle_name": middle,
        "surname": surname, "no_middle": no_middle,
    }
    full_name = " ".join(part for part in (first, middle, surname) if part)
    return values, full_name

def parse_affiliation(form, user_type, errors):
    """Validate the details that depend on the user type.
    Students: student number, program, year level.
    Faculty / Staff: employee ID, college/department or office.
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
        elif not re.search(r"[0-9]", vals[key]):
            errors[key] = "Your ID must include at least one number, e.g. 2024-00123."

    def check_text(key, label):
        if form.get(key, "")[:1].isspace():
            errors[key] = f"Start your {label} without a space."
        elif not vals[key]:
            errors[key] = f"Please enter your {label}."
        elif not 2 <= len(vals[key]) <= 80 or not all(word.isalpha() for word in vals[key].split()):
            errors[key] = "Use letters and spaces only (2-80 characters)."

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
            "college or department" if user_type == "FACULTY" else "office",
        )
        fields = {
            "id_number": vals["employee_id"],
            "department": vals["department"],
            "year_level": None,
        }
    return vals, fields

def password_error(pw):
    if any(char.isspace() for char in pw):
        return "Passwords cannot contain spaces."
    ok = (
        8 <= len(pw) <= 64
        and re.search(r"[A-Z]", pw)
        and re.search(r"[a-z]", pw)
        and re.search(r"[0-9]", pw)
        and re.search(r"[^A-Za-z0-9\s]", pw)
    )
    return "" if ok else "Password does not meet all the requirements."

# ------------------------------------------------------------------ #
#  Supabase helpers                                                  #
# ------------------------------------------------------------------ #
def get_supabase():
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError("Missing SUPABASE_URL or SUPABASE_KEY in .env")
    return create_client(SUPABASE_URL, SUPABASE_KEY)

def admin_available():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_KEY)

_admin_client = None
_admin_lock = threading.Lock()


def get_admin_client():
    """Server-side client that bypasses RLS. Never expose this key.
    One client is created and reused, so database calls keep their connection
    open instead of reconnecting every time (much faster)."""
    global _admin_client
    if not admin_available():
        raise RuntimeError("Missing SUPABASE_SERVICE_KEY in .env")
    if _admin_client is None:
        with _admin_lock:
            if _admin_client is None:
                _admin_client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)
    return _admin_client


# ---- tiny in-memory cache (per server process) ---------------------------
_MISS = object()
_cache = {}
_cache_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=6)


def cache_get(key, seconds):
    with _cache_lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < seconds:
        return hit[1]
    return _MISS


def cache_set(key, value):
    with _cache_lock:
        _cache[key] = (time.time(), value)
    return value


def cache_drop(prefix):
    with _cache_lock:
        for key in [k for k in _cache if k.startswith(prefix)]:
            del _cache[key]


def run_parallel(*calls):
    """Run independent database calls at the same time and return their results in order.
    The calls must only use the database (no Flask request data)."""
    futures = [_pool.submit(call) for call in calls]
    return [f.result() for f in futures]

def load_profile(user_id, *, fresh=False):
    """The signed-in person's profile. Cached for 10 seconds so a page does not
    ask the database about the same person again and again."""
    if not user_id:
        return None
    key = f"profile:{user_id}"
    hit = _MISS if fresh else cache_get(key, 10)
    if hit is not _MISS:
        return dict(hit) if hit else None
    try:
        result = (
            get_admin_client().table("users")
            .select(PROFILE_COLUMNS)
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
        row = result.data[0] if result.data else None
        cache_set(key, row)
        return dict(row) if row else None
    except Exception:
        current_app.logger.exception("Profile lookup failed")
        return None


def drop_profile(user_id):
    """Call after changing a person's profile or status so the change shows immediately."""
    cache_drop(f"profile:{user_id}")

def role_of(profile):
    role = (profile.get("role") or "").strip().upper()
    if role == ROLE_ADMIN:
        return ROLE_ADMIN
    if role == ROLE_STAFF:
        return ROLE_STAFF
    return ROLE_REQUESTER

def status_of(profile):
    # An account its owner deleted always counts as deleted, even if its status
    # label was changed afterwards.
    if profile.get("deleted_at") or (profile.get("email") or "").endswith("@deleted.invalid"):
        return STATUS_DELETED
    return (profile.get("status") or STATUS_PENDING).strip().upper()

def role_label(profile):
    role = role_of(profile)
    if role == ROLE_ADMIN:
        if "email" not in profile:
            return "Admin"
        return "Main Admin" if is_main_admin(profile) else "Second Admin (view only)"
    if role == ROLE_STAFF:
        return "ICT Staff"
    return USER_TYPES.get((profile.get("user_type") or "").upper(), "Requester")

def find_user(identifier):
    """Usernames are exact. Email addresses are case-insensitive."""
    query = get_admin_client().table("users").select("user_id, username, email")
    if "@" in identifier:
        pattern = re.sub(r"([\\%_])", r"\\\1", identifier)
        query = query.ilike("email", pattern)
    else:
        query = query.eq("username", identifier)
    rows = query.limit(1).execute().data
    row = rows[0] if rows else None
    if row and "@" in identifier and row["email"].casefold() != identifier.casefold():
        return None
    return row

def find_by_id_number(id_number):
    result = (
        get_admin_client().table("users")
        .select("user_id, id_number")
        .ilike("id_number", id_number.strip().upper())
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
        .select(PROFILE_COLUMNS)
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    return result.data or []

# ------------------------------------------------------------------ #
#  Session, CSRF, cache control, access control                      #
# ------------------------------------------------------------------ #
def start_session(user, sb_session, profile, *, remember=False):
    session.clear()
    remember = remember and role_of(profile) != ROLE_ADMIN
    lifetime = timedelta(days=30) if remember else timedelta(hours=8)
    session.permanent = remember
    session["session_version"] = profile.get("session_version")
    session["expires_at"] = time.time() + lifetime.total_seconds()
    sid = str(uuid.uuid4())
    get_admin_client().table("login_sessions").delete().lt("expires_at", now_iso()).execute()
    get_admin_client().table("login_sessions").insert({
        "id": sid, "user_id": user.id,
        "expires_at": (datetime.now(timezone.utc) + lifetime).isoformat(),
        "closing_at": None if remember else (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
    }).execute()
    session["tab_id"] = sid
    session["new_tab_session"] = True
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

def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("access_token"):
            if request.method == "GET":          # e.g. after scanning a QR label
                session["next"] = request.full_path.rstrip("?")
            flash("Please log in first.", "error")
            return redirect(url_for("login"))

        # Re-check on every request so an admin disabling an account
        # takes effect immediately.
        profile = load_profile(session.get("user_id"), fresh=request.method not in ("GET", "HEAD", "OPTIONS"))
        if (profile is None or session.get("session_version") != profile.get("session_version")
                or (session.permanent and role_of(profile) == ROLE_ADMIN)):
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
        if is_read_only_admin(profile) and request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.endpoint not in ("account.password", "account.read_all"):
                abort(403)
        touch_presence(profile["user_id"])
        if role_of(profile) == ROLE_STAFF or is_main_admin(profile):
            maybe_assign_waiting()
        if is_main_admin(profile):
            sync_email_confirmations(background=True)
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

# ------------------------------------------------------------------ #
#  Password helpers: history (hashed), reset tokens, notifications   #
# ------------------------------------------------------------------ #
METHOD_LABELS = {
    "email_link": "a reset link sent to your email",
    "email_otp": "a one-time code sent to your email",
    "account_settings": "the Change Password page (confirmed by email)",
}

def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()

def mask_email(email):
    name, _, domain = (email or "").partition("@")
    return f"{name[:1]}***@{domain}" if domain else "your email"

class EmailLinkError(RuntimeError):
    """Raised when we cannot build a trustworthy link for an email."""


def app_url(endpoint, **values):
    """Absolute URL placed inside emails.

    In production APP_BASE_URL MUST be set, so links always point at your real
    site and can never be hijacked through a forged Host header. While
    developing (debug mode) the address of the current request is used."""
    base = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    if base:
        return base + url_for(endpoint, **values)
    if current_app.debug:
        return url_for(endpoint, _external=True, **values)
    raise EmailLinkError("APP_BASE_URL is not set")


def safe_app_url(endpoint, **values):
    try:
        return app_url(endpoint, **values)
    except EmailLinkError:
        return ""

def record_password(user_id, password, source):
    """Store a HASH of the password in public.password_history."""
    try:
        get_admin_client().table("password_history").insert({
            "user_id": user_id,
            "password_hash": generate_password_hash(password),
            "changed_via": source,
        }).execute()
    except Exception:
        current_app.logger.exception("Could not record password history")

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
        current_app.logger.exception("Password history lookup failed")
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
        current_app.logger.exception("Password update failed")
        if "different" in str(exc).lower():
            return "Please choose a password different from your current one.", False
        return "Could not update the password. Please try again.", False

    record_password(user_id, new_password, source)
    audit(user_id, "PASSWORD_CHANGED", "user", user_id, via=source)

    emailed = False
    profile = load_profile(user_id)
    if profile and profile.get("email"):
        when = datetime.now(local_tz()).strftime("%B %d, %Y at %I:%M %p") + f" ({tz_label()})"
        result = mailer.send_password_changed(
            profile["email"],
            profile.get("full_name") or profile.get("username") or "there",
            when, METHOD_LABELS.get(source, source),
            safe_app_url("forgot_password"), allow_console=current_app.debug,
        )
        emailed = result in ("sent", "console")
    return "", emailed

def create_reset_token(user_id, purpose="RESET"):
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
        "purpose": purpose,
        "token_hash": hash_token(token),   # only the hash is stored
        "expires_at": (now + timedelta(minutes=RESET_TOKEN_MINUTES)).isoformat(),
    }).execute()
    return token

def find_valid_token(token, purpose="RESET"):
    now = datetime.now(timezone.utc).isoformat()
    result = (
        get_admin_client().table("password_reset_tokens")
        .select("id, user_id")
        .eq("token_hash", hash_token(token))
        .eq("purpose", purpose)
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

RESET_CODE_MINUTES = 10

def reset_code_hash(challenge, code):
    return hmac.new(
        current_app.secret_key.encode(), f"reset-code:{challenge}:{code}".encode(),
        hashlib.sha256,
    ).hexdigest()

def create_reset_code(user_id):
    tokens = get_admin_client().table("password_reset_tokens")
    now = datetime.now(timezone.utc)
    recent = tokens.select("id").eq("user_id", user_id).eq("purpose", "OTP") \
        .gte("created_at", (now - timedelta(hours=1)).isoformat()).limit(RESET_EMAILS_PER_HOUR).execute()
    if len(recent.data or []) >= RESET_EMAILS_PER_HOUR:
        return None

    tokens.update({"used_at": now.isoformat()}).eq("user_id", user_id) \
        .eq("purpose", "OTP").is_("used_at", "null").execute()
    challenge = str(uuid.uuid4())
    code = f"{secrets.randbelow(1_000_000):06d}"
    tokens.insert({
        "id": challenge,
        "user_id": user_id,
        "purpose": "OTP",
        "token_hash": reset_code_hash(challenge, code),
        "expires_at": (now + timedelta(minutes=RESET_CODE_MINUTES)).isoformat(),
    }).execute()
    return challenge, code

def active_reset_code(tokens, challenge, now):
    return tokens.eq("id", challenge).eq("purpose", "OTP") \
        .is_("used_at", "null").gt("expires_at", now)

def verify_reset_code(challenge, code):
    tokens = get_admin_client().table("password_reset_tokens")
    now = datetime.now(timezone.utc)
    record = active_reset_code(tokens.select("token_hash, attempts"), challenge, now.isoformat()) \
        .lt("attempts", MAX_RECOVERY_ATTEMPTS).execute().data
    if not record:
        return None

    row = record[0]
    reserved = active_reset_code(
        tokens.update({"attempts": row["attempts"] + 1}), challenge, now.isoformat()
    ).eq("attempts", row["attempts"]).eq("token_hash", row["token_hash"]).execute().data
    if not reserved or not hmac.compare_digest(row["token_hash"], reset_code_hash(challenge, code)):
        return None

    grant = secrets.token_urlsafe(32)
    updated = active_reset_code(tokens.update({
        "token_hash": hash_token(grant),
        "attempts": MAX_RECOVERY_ATTEMPTS,
        "expires_at": (now + timedelta(minutes=RESET_CODE_MINUTES)).isoformat(),
    }), challenge, now.isoformat()).eq("token_hash", row["token_hash"]).execute().data
    return grant if updated else None

def claim_reset_grant(challenge, grant):
    now = now_iso()
    tokens = get_admin_client().table("password_reset_tokens")
    claimed = active_reset_code(tokens.update({"used_at": now}), challenge, now) \
        .eq("token_hash", hash_token(grant)).execute().data
    return claimed[0] if claimed else None

def release_reset_grant(record):
    # Release an unsuccessful claim only if no newer request has replaced it.
    tokens = get_admin_client().table("password_reset_tokens")
    newer = tokens.select("id").eq("user_id", record["user_id"]).eq("purpose", "OTP") \
        .gt("created_at", record["created_at"]).limit(1).execute().data
    if not newer:
        tokens.update({"used_at": None}).eq("id", record["id"]) \
            .eq("used_at", record["used_at"]).execute()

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
#  Ticket constants                                                  #
# ------------------------------------------------------------------ #
PRIORITIES = {"LOW": "Low", "NORMAL": "Normal", "HIGH": "High", "URGENT": "Urgent"}
PRIORITY_HELP = {
    "LOW": "Minor issue, no rush",
    "NORMAL": "Affects my work, but I can manage",
    "HIGH": "Blocks my work or a class activity",
    "URGENT": "Affects many people or a critical service",
}
TICKET_STATUSES = ["OPEN", "ASSIGNED", "IN PROGRESS", "ON HOLD", "RESOLVED", "CLOSED"]
STATUS_LABELS = {
    "OPEN": "Open", "ASSIGNED": "Assigned", "IN PROGRESS": "In Progress",
    "ON HOLD": "On Hold", "RESOLVED": "Resolved", "CLOSED": "Closed",
}
ACTIVE_STATUSES = ("OPEN", "ASSIGNED", "IN PROGRESS", "ON HOLD")   # not solved yet
CLOCK_RUNNING = ("OPEN", "ASSIGNED", "IN PROGRESS")                # target time keeps counting
SOURCES = {"WEB": "Website", "WALK_IN": "Walk-in", "PHONE": "Phone call", "OTHER": "Other"}
ASSET_TYPES = ["Computer", "Laptop", "Printer", "Projector", "Display / TV", "Network device",
               "Server", "Peripheral", "Other"]
ASSET_STATUSES = {"ACTIVE": "In use", "IN_REPAIR": "In repair", "RETIRED": "Retired"}
TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,39}$")
TIMEZONES = {
    "Asia/Manila": ("Philippines (Manila)", "PHT"),
    "UTC": ("UTC", "UTC"),
    "Asia/Singapore": ("Singapore", "SGT"),
    "Asia/Tokyo": ("Japan (Tokyo)", "JST"),
    "Asia/Dubai": ("UAE (Dubai)", "GST"),
}
PAGE_SIZE = 12

DEFAULT_SETTINGS = {
    "registration_open": "true",
    "email_ticket_updates": "true",
    "email_account_updates": "true",
    "auto_assign": "true",
    "outage_threshold": "3",
    "sla_hours_urgent": "4", "sla_hours_high": "24",
    "sla_hours_normal": "72", "sla_hours_low": "120",
    "response_hours_urgent": "1", "response_hours_high": "4",
    "response_hours_normal": "8", "response_hours_low": "24",
    "timezone": "Asia/Manila",
    "support_contact": "IT Support Office",
    "office_days": "1,2,3,4,5", "office_start": "08:00", "office_end": "17:00",
    "after_hours_reply": "true",
}
PHONE_RE = re.compile(r"^09\d{9}$")


# ------------------------------------------------------------------ #
#  Small helpers: text, phone, dates, CSV, search                    #
# ------------------------------------------------------------------ #
def cap_first(value):
    value = " ".join((value or "").split())
    return value[:1].upper() + value[1:]


def check_text(errors, key, value, label, min_len=1, max_len=200):
    if not value:
        errors[key] = f"Please enter the {label}."
    elif len(value) < min_len:
        errors[key] = f"Please enter at least {min_len} characters."
    elif len(value) > max_len:
        errors[key] = f"Please keep it under {max_len} characters."


def normalize_phone(raw):
    """Philippine mobile number. Returns (value_or_None, error)."""
    raw = re.sub(r"[\s\-()]", "", raw or "")
    if not raw:
        return None, ""
    if raw.startswith("+63"):
        raw = "0" + raw[3:]
    elif raw.startswith("63") and len(raw) == 12:
        raw = "0" + raw[2:]
    if not PHONE_RE.match(raw):
        return None, "Enter a valid mobile number, e.g. 0917 123 4567."
    return raw, ""


def clean_search(q):
    return re.sub(r"[^\w .@#/-]", "", q or "").strip()[:60]


def csv_safe(value):
    """Stops spreadsheet 'formula injection' in exported files."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def parse_ts(value):
    """Parse the timestamps returned by Supabase on any Python 3.8+."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    s = str(value).strip().replace("Z", "+00:00")
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", s)
    if not m:
        return None
    day, clock, frac, tz = m.groups()
    frac = "." + frac[:6].ljust(6, "0") if frac else ""
    tz = tz or "+00:00"
    if re.fullmatch(r"[+-]\d{2}", tz):
        tz += ":00"
    try:
        dt = datetime.fromisoformat(f"{day}T{clock}{frac}{tz}")
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def local_tz():
    """Time zone chosen by the admin (System Settings). Falls back to Philippine time."""
    name = "Asia/Manila"
    try:
        name = get_settings().get("timezone", name)
    except Exception:
        pass
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return PH_TZ


def tz_label():
    name = "Asia/Manila"
    try:
        name = get_settings().get("timezone", name)
    except Exception:
        pass
    return TIMEZONES.get(name, (name, name))[1]


def fmt_dt(value):
    dt = parse_ts(value)
    if not dt:
        return "-"
    return dt.astimezone(local_tz()).strftime("%b %d, %Y %I:%M %p").replace(" 0", " ")


def fmt_day(value):
    dt = parse_ts(value)
    return dt.astimezone(local_tz()).strftime("%b %d, %Y").replace(" 0", " ") if dt else "-"


def hours_between(start, end):
    a, b = parse_ts(start), parse_ts(end)
    if not a or not b:
        return None
    return max((b - a).total_seconds() / 3600, 0)


def fmt_hours(hours):
    if hours is None:
        return "-"
    if hours < 1:
        return f"{round(hours * 60)} min"
    if hours < 48:
        return f"{hours:.1f} h"
    return f"{hours / 24:.1f} days"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------ #
#  Simple in-memory rate limiter (per server process)                #
# ------------------------------------------------------------------ #
_hits = {}
_hits_lock = threading.Lock()


def rate_blocked(key, limit, window_seconds):
    now = time.time()
    with _hits_lock:
        recent = [t for t in _hits.get(key, []) if now - t < window_seconds]
        _hits[key] = recent
        return len(recent) >= limit


def rate_hit(key):
    with _hits_lock:
        _hits.setdefault(key, []).append(time.time())


def rate_reset(key):
    with _hits_lock:
        _hits.pop(key, None)


# ------------------------------------------------------------------ #
#  System settings (editable by the admin)                           #
# ------------------------------------------------------------------ #
def get_settings():
    if "settings" in g:
        return g.settings
    data = cache_get("settings", 30)
    if data is _MISS:
        data = dict(DEFAULT_SETTINGS)
        try:
            rows = (
                get_admin_client().table("system_settings")
                .select("setting_key, setting_value").execute()
            ).data or []
            for row in rows:
                data[row["setting_key"]] = row["setting_value"]
            cache_set("settings", data)
        except Exception:
            current_app.logger.exception("Could not load system settings")
    g.settings = data
    return data

def setting_on(key):
    return str(get_settings().get(key, "false")).lower() in ("1", "true", "yes", "on")


def sla_hours(priority):
    key = f"sla_hours_{(priority or 'normal').lower()}"
    try:
        return int(get_settings().get(key, DEFAULT_SETTINGS.get(key, "72")))
    except (TypeError, ValueError):
        return int(DEFAULT_SETTINGS.get(key, "72"))


def save_settings(values, actor_id):
    rows = [
        {"setting_key": k, "setting_value": str(v),
         "updated_by": actor_id, "updated_at": now_iso()}
        for k, v in values.items()
    ]
    get_admin_client().table("system_settings") \
        .upsert(rows, on_conflict="setting_key").execute()
    cache_drop("settings")
    g.pop("settings", None)


# ------------------------------------------------------------------ #
#  Audit log, notifications, emails about tickets                    #
# ------------------------------------------------------------------ #
def audit(actor_id, action, entity, entity_id=None, **details):
    try:
        get_admin_client().table("audit_logs").insert({
            "actor_id": actor_id, "action": action, "entity": entity,
            "entity_id": None if entity_id is None else str(entity_id),
            "details": {k: str(v) for k, v in details.items()},
        }).execute()
    except Exception:
        current_app.logger.exception("Audit log failed")


def add_notification(user_id, title, message, ticket_id=None):
    try:
        get_admin_client().table("notifications").insert({
            "user_id": user_id, "ticket_id": ticket_id,
            "title": title, "message": message,
        }).execute()
    except Exception:
        current_app.logger.exception("Could not save notification")


def notify_roles(roles, title, message, ticket_id=None, exclude=None):
    """In-app notification for every active user holding one of the roles."""
    try:
        users = (
            get_admin_client().table("users").select("user_id")
            .eq("status", STATUS_ACTIVE).in_("role", list(roles)).execute()
        ).data or []
        rows = [
            {"user_id": u["user_id"], "ticket_id": ticket_id,
             "title": title, "message": message}
            for u in users if u["user_id"] != exclude
        ]
        if rows:
            get_admin_client().table("notifications").insert(rows).execute()
    except Exception:
        current_app.logger.exception("Could not notify roles")


def unread_count(user_id):
    hit = cache_get(f"unread:{user_id}", 15)
    if hit is not _MISS:
        return hit
    try:
        rows = (
            get_admin_client().table("notifications").select("notification_id")
            .eq("user_id", user_id).is_("read_at", "null").limit(99).execute()
        ).data or []
        return cache_set(f"unread:{user_id}", len(rows))
    except Exception:
        return 0


def drop_unread(user_id):
    cache_drop(f"unread:{user_id}")

def email_event(profile, subject, heading, message, endpoint=None, kind="ticket", **values):
    """Send a notification email in the background. Never blocks the page and
    never raises. kind: "ticket" or "account" (each has its own admin switch)."""
    switch = "email_account_updates" if kind == "account" else "email_ticket_updates"
    if not profile or not profile.get("email") or not setting_on(switch):
        return
    link = safe_app_url(endpoint, **values) if endpoint else ""
    name = profile.get("full_name") or profile.get("username") or "there"
    debug = current_app.debug
    threading.Thread(
        target=mailer.send_notice,
        args=(profile["email"], subject, heading, name, message, link, debug),
        daemon=True,
    ).start()


def notify_user(user_id, title, message, ticket_id=None, email=True):
    """In-app notification plus (optionally) an email that links to the ticket."""
    add_notification(user_id, title, message, ticket_id)
    if email:
        profile = load_profile(user_id)
        if profile and status_of(profile) == STATUS_ACTIVE:
            if ticket_id:
                email_event(profile, title, title, message,
                            "tickets.detail", ticket_id=ticket_id)
            else:
                email_event(profile, title, title, message, "dashboard")


# ------------------------------------------------------------------ #
#  Lookups used by several pages                                     #
# ------------------------------------------------------------------ #
def names_for(ids):
    ids = list({i for i in ids if i})
    if not ids:
        return {}
    rows = (
        get_admin_client().table("users")
        .select("user_id, full_name, username, role, user_type")
        .in_("user_id", ids).execute()
    ).data or []
    return {r["user_id"]: r for r in rows}


def list_staff(active_only=True):
    query = (
        get_admin_client().table("users")
        .select("user_id, full_name, username").eq("role", ROLE_STAFF)
    )
    if active_only:
        query = query.eq("status", STATUS_ACTIVE)
    return query.order("full_name").execute().data or []


def list_categories(active_only=True):
    key = f"cats:{active_only}"
    hit = cache_get(key, 60)
    if hit is not _MISS:
        return [dict(c) for c in hit]
    query = get_admin_client().table("categories").select("*")
    if active_only:
        query = query.eq("is_active", True)
    rows = query.order("category_name").execute().data or []
    cache_set(key, rows)
    return [dict(c) for c in rows]

def record_history(ticket_id, actor_id, action, previous=None, new=None, notes=None):
    try:
        get_admin_client().table("ticket_history").insert({
            "ticket_id": ticket_id, "updated_by": actor_id, "action": action,
            "previous_status": previous, "new_status": new, "notes": notes,
        }).execute()
    except Exception:
        current_app.logger.exception("Could not record ticket history")



# ------------------------------------------------------------------ #
#  Text helpers, safe actions, response targets                      #
# ------------------------------------------------------------------ #
def cap_first_ml(text):
    """Multi-line text: first letter is a capital, line breaks are kept."""
    text = (text or "").strip()
    return text[:1].upper() + text[1:]


def guarded(view):
    """Wrap a POST action: if something unexpected fails (for example a table is
    missing in the database), log it and show a friendly message with a reference
    code instead of an 'Internal Server Error' page."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except HTTPException:
            raise
        except Exception as exc:
            ref = secrets.token_hex(3).upper()
            current_app.logger.exception("Action failed [%s]: %s %s", ref, request.method, request.path)
            text = (f"Something went wrong and your change was not saved (reference {ref}). "
                    "Please try again. If it keeps happening, tell the administrator.")
            profile = g.get("profile")
            if profile and role_of(profile) == ROLE_ADMIN:
                text += f" Details for the administrator: {str(exc)[:240]} (see Admin > System Health)."
            flash(text, "error")
            if "ticket_id" in kwargs:
                return redirect(url_for("tickets.detail", ticket_id=kwargs["ticket_id"]))
            return redirect(url_for("dashboard"))
    return wrapper

def hours_setting(prefix, priority):
    key = f"{prefix}_hours_{(priority or 'normal').lower()}"
    try:
        return max(int(get_settings().get(key, DEFAULT_SETTINGS.get(key, "8"))), 1)
    except (TypeError, ValueError):
        return int(DEFAULT_SETTINGS.get(key, "8"))


def response_hours(priority):
    return hours_setting("response", priority)


# ------------------------------------------------------------------ #
#  Office hours, "online now" and smart assignment                   #
# ------------------------------------------------------------------ #
WEEKDAYS = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat", 7: "Sun"}
WEEKDAY_NAMES = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday",
                 5: "Friday", 6: "Saturday", 7: "Sunday"}
ONLINE_SECONDS = 150           # "online now" = the site was open and visible in the last 2.5 minutes
PRIORITY_WEIGHT = {"URGENT": 4, "HIGH": 3, "NORMAL": 2, "LOW": 1}   # how much a ticket weighs on a technician
_DEFAULT_OPEN = datetime(2000, 1, 1, 8, 0).time()
_DEFAULT_CLOSE = datetime(2000, 1, 1, 17, 0).time()


def parse_clock(text, default):
    try:
        return datetime.strptime(str(text).strip(), "%H:%M").time()
    except (TypeError, ValueError):
        return default


def fmt_clock(value):
    return datetime.combine(datetime(2000, 1, 1), value).strftime("%I:%M %p").lstrip("0")


def office_config():
    """(set of ISO weekdays 1-7, opening time, closing time). Same hours for every technician."""
    s = get_settings()
    days = {int(x) for x in str(s.get("office_days", "")).split(",")
            if x.strip().isdigit() and 1 <= int(x) <= 7} or {1, 2, 3, 4, 5}
    start = parse_clock(s.get("office_start"), _DEFAULT_OPEN)
    end = parse_clock(s.get("office_end"), _DEFAULT_CLOSE)
    if end <= start:
        start, end = _DEFAULT_OPEN, _DEFAULT_CLOSE
    return days, start, end


def office_closures():
    """{date: reason} for holidays / closed days (cached for a minute)."""
    hit = cache_get("closures", 60)
    if hit is not _MISS:
        return hit
    found = {}
    try:
        rows = get_admin_client().table("office_closures").select("closure_date, reason").execute().data or []
        for row in rows:
            try:
                found[datetime.strptime(str(row["closure_date"])[:10], "%Y-%m-%d").date()] = row.get("reason") or ""
            except (TypeError, ValueError):
                pass
    except Exception:
        current_app.logger.exception("Could not load office closures")
    return cache_set("closures", found)


def is_open_at(moment=None):
    days, start, end = office_config()
    local = (moment or datetime.now(timezone.utc)).astimezone(local_tz())
    if local.isoweekday() not in days or local.date() in office_closures():
        return False
    return start <= local.time() < end


def next_open_time(moment=None):
    """Now if the office is open, otherwise the next opening time."""
    moment = moment or datetime.now(timezone.utc)
    days, start, end = office_config()
    tz, closures = local_tz(), office_closures()
    local = moment.astimezone(tz)
    day = local.date()
    for _ in range(400):
        if day.isoweekday() in days and day not in closures:
            opens = datetime.combine(day, start, tzinfo=tz)
            closes = datetime.combine(day, end, tzinfo=tz)
            if local < closes:
                return max(local, opens)
        day += timedelta(days=1)
        local = datetime.combine(day, datetime.min.time(), tzinfo=tz)
    return moment


def add_working_hours(start, hours):
    """The moment `hours` of office time have passed since `start`.
    Time outside office hours (nights, weekends, holidays) does not count."""
    days, st, en = office_config()
    tz = local_tz()
    remaining = float(hours) * 3600
    current = next_open_time(start)
    for _ in range(2000):
        local = current.astimezone(tz)
        closes = datetime.combine(local.date(), en, tzinfo=tz)
        room = (closes - local).total_seconds()
        if remaining <= room:
            return local + timedelta(seconds=remaining)
        remaining -= room
        current = next_open_time(closes)
    return start + timedelta(hours=hours)


def days_label(days):
    days = sorted(days)
    if len(days) == 7:
        return "every day"
    if len(days) > 2 and days == list(range(days[0], days[-1] + 1)):
        return f"{WEEKDAYS[days[0]]} to {WEEKDAYS[days[-1]]}"
    return ", ".join(WEEKDAYS[d] for d in days)


def office_summary():
    days, start, end = office_config()
    return f"{days_label(days)}, {fmt_clock(start)} to {fmt_clock(end)}"


def fmt_when(moment):
    """'today at 8:00 AM', 'tomorrow at 8:00 AM' or 'Mon, Dec 7 at 8:00 AM'."""
    tz = local_tz()
    local = moment.astimezone(tz)
    today = datetime.now(tz).date()
    clock = fmt_clock(local.time())
    if local.date() == today:
        return f"today at {clock}"
    if local.date() == today + timedelta(days=1):
        return f"tomorrow at {clock}"
    return local.strftime("%a, %b %d").replace(" 0", " ") + f" at {clock}"


def office_status():
    """What the pages say about the office: open or closed, and when it opens next."""
    now = datetime.now(timezone.utc)
    days, start, end = office_config()
    summary = office_summary()
    if is_open_at(now):
        return {"open": True, "summary": summary, "detail": f"Open now until {fmt_clock(end)}"}
    return {"open": False, "summary": summary,
            "detail": f"Closed right now. Opens {fmt_when(next_open_time(now))}"}


# ---- "online now" ------------------------------------------------- #
_seen_written = {}


def touch_presence(user_id):
    """Remember that this person has the site open (written at most once every 45 seconds)."""
    if not user_id:
        return
    now = time.time()
    if now - _seen_written.get(user_id, 0) < 45:
        return
    _seen_written[user_id] = now
    try:
        get_admin_client().table("users").update({"last_seen_at": now_iso()}).eq("user_id", user_id).execute()
    except Exception:
        current_app.logger.exception("Could not save presence")


def clear_presence(user_id):
    """Logging out means offline straight away."""
    _seen_written.pop(user_id, None)
    try:
        get_admin_client().table("users").update({"last_seen_at": None}).eq("user_id", user_id).execute()
    except Exception:
        current_app.logger.exception("Could not clear presence")


def is_online(row):
    seen = parse_ts((row or {}).get("last_seen_at"))
    return bool(seen) and (datetime.now(timezone.utc) - seen).total_seconds() <= ONLINE_SECONDS


def last_seen_text(row):
    seen = parse_ts((row or {}).get("last_seen_at"))
    if not seen:
        return "Not online"
    seconds = (datetime.now(timezone.utc) - seen).total_seconds()
    if seconds <= ONLINE_SECONDS:
        return "Online now"
    if seconds < 3600:
        return f"Last seen {int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"Last seen {int(seconds // 3600)} h ago"
    return "Last seen " + fmt_dt(row.get("last_seen_at"))


# ---- who receives tickets ------------------------------------------ #
def assignable_people():
    """People who may receive tickets automatically RIGHT NOW: the office is open and they are
    online. ICT staff must also be switched to on duty. Admins are only a fallback."""
    empty = {"staff": [], "admins": [], "skills": {}, "loads": {}}
    if not is_open_at():
        return empty
    admin = get_admin_client()
    people = (
        admin.table("users").select("user_id, full_name, email, role, is_available, last_seen_at")
        .in_("role", [ROLE_STAFF, ROLE_ADMIN]).eq("status", STATUS_ACTIVE).execute()
    ).data or []
    online = [p for p in people if is_online(p)]
    staff = [p for p in online if p["role"] == ROLE_STAFF and p.get("is_available", True)]
    admins = [p for p in online if is_main_admin(p)]
    ids = [p["user_id"] for p in staff + admins]
    if not ids:
        return empty
    skills = {}
    if staff:
        rows = (
            admin.table("staff_skills").select("staff_id, category_id")
            .in_("staff_id", [p["user_id"] for p in staff]).execute()
        ).data or []
        for r in rows:
            skills.setdefault(r["staff_id"], set()).add(r["category_id"])
    loads = {}
    busy = (
        admin.table("tickets").select("assigned_staff_id, priority").in_("assigned_staff_id", ids)
        .in_("status", ["ASSIGNED", "IN PROGRESS", "ON HOLD"]).limit(5000).execute()
    ).data or []
    for r in busy:
        loads[r["assigned_staff_id"]] = loads.get(r["assigned_staff_id"], 0) + PRIORITY_WEIGHT.get(r["priority"], 2)
    return {"staff": staff, "admins": admins, "skills": skills, "loads": loads}


def choose_assignee(category_id, pool):
    """Skilled technician first, then any technician on duty, then an online admin.
    Within the group: the lightest workload (urgent tickets weigh more)."""
    staff = pool["staff"]
    skilled = [s for s in staff if category_id in pool["skills"].get(s["user_id"], set())]
    candidates = skilled or staff or pool["admins"]
    if not candidates:
        return None
    return min(candidates, key=lambda p: (pool["loads"].get(p["user_id"], 0), p.get("full_name") or ""))


def pick_technician(category_id):
    """Who should get a new ticket right now? A user row, or None (the ticket then waits in the queue)."""
    return choose_assignee(int(category_id), assignable_people())


def assign_waiting_tickets(limit=30):
    """Give tickets that are waiting in the queue to whoever can take them now, most urgent first."""
    if not setting_on("auto_assign") or not is_open_at():
        return 0
    admin = get_admin_client()
    waiting = (
        admin.table("ticket_details")
        .select("ticket_id, ticket_number, title, priority, category_id, requester_id")
        .eq("status", "OPEN").is_("assigned_staff_id", "null")
        .order("queue_rank").order("created_at").limit(limit).execute()
    ).data or []
    if not waiting:
        return 0
    pool = assignable_people()
    count = 0
    for t in waiting:
        who = choose_assignee(t["category_id"], pool)
        if not who:
            break
        done = (
            admin.table("tickets").update({"assigned_staff_id": who["user_id"], "status": "ASSIGNED"})
            .eq("ticket_id", t["ticket_id"]).is_("assigned_staff_id", "null").eq("status", "OPEN").execute()
        )
        if not done.data:
            continue                      # someone else took it a moment ago
        pool["loads"][who["user_id"]] = pool["loads"].get(who["user_id"], 0) + PRIORITY_WEIGHT.get(t["priority"], 2)
        record_history(t["ticket_id"], None, "ASSIGNED", "OPEN", "ASSIGNED",
                       f"Assigned to {who['full_name']} from the waiting queue (on duty and online)")
        notify_user(who["user_id"], f"Ticket {t['ticket_number']} assigned to you",
                    f"\"{t['title']}\" ({PRIORITIES.get(t['priority'], t['priority'])} priority) was waiting "
                    f"in the queue and is now assigned to you.", t["ticket_id"])
        notify_user(t["requester_id"], f"Ticket {t['ticket_number']} was assigned",
                    f"{who['full_name']} is now handling your ticket \"{t['title']}\".", t["ticket_id"])
        count += 1
    return count


_sweep = {"at": 0.0}


def maybe_assign_waiting(force=False):
    """Run the queue sweep at most once every 45 seconds (called when staff or admins use the site)."""
    if not force and time.time() - _sweep["at"] < 45:
        return
    _sweep["at"] = time.time()
    try:
        assign_waiting_tickets()
    except Exception:
        current_app.logger.exception("Assigning waiting tickets failed")


def alert_admins(title, message, ticket_id=None):
    """In-app notice plus email to every active administrator."""
    try:
        admins = (
            get_admin_client().table("users").select("user_id")
            .eq("role", ROLE_ADMIN).eq("status", STATUS_ACTIVE).execute()
        ).data or []
        for a in admins:
            notify_user(a["user_id"], title, message, ticket_id)
    except Exception:
        current_app.logger.exception("Could not alert administrators")


# ---- main administrator and account removal ------------------------ #
def is_main_admin(profile):
    """The main administrator is the admin whose email is the one that sends the system's emails
    (MAIL_FROM). Other administrators cannot delete, disable or demote it."""
    sender = (mailer.sender_address() or "").strip().lower()
    email = ((profile or {}).get("email") or "").strip().lower()
    return bool(sender) and email == sender and role_of(profile or {}) == ROLE_ADMIN


# ---- email confirmation comes before admin approval ----------------- #
def auth_confirmed_at(user_id):
    """Ask Supabase Auth whether this person opened their confirmation link (None = not yet)."""
    result = get_admin_client().auth.admin.get_user_by_id(user_id)
    when = getattr(getattr(result, "user", None), "email_confirmed_at", None)
    if not when:
        return None
    return when.isoformat() if hasattr(when, "isoformat") else str(when)


def announce_registration(user_id):
    """Tell the administrators about a registration, once, and only after the email is confirmed."""
    admin = get_admin_client()
    rows = (
        admin.table("users").select("user_id, full_name, user_type, status, email_confirmed_at, admin_notified_at")
        .eq("user_id", user_id).limit(1).execute()
    ).data or []
    if not rows:
        return False
    p = rows[0]
    if p["status"] != STATUS_PENDING or not p.get("email_confirmed_at") or p.get("admin_notified_at"):
        return False
    claimed = (
        admin.table("users").update({"admin_notified_at": now_iso()})
        .eq("user_id", user_id).is_("admin_notified_at", "null").execute()
    )
    if not claimed.data:
        return False                       # another request announced it a moment ago
    label = USER_TYPES.get((p.get("user_type") or "").upper(), "User")
    notify_roles([ROLE_ADMIN], "New registration waiting for approval",
                 f"{p['full_name']} ({label}) confirmed their email and is waiting for approval.")
    cache_drop("dash:")
    return True


def mark_email_confirmed(user_id, when=None):
    """Remember that the person confirmed their email, then tell the administrators."""
    try:
        get_admin_client().table("users").update({"email_confirmed_at": when or now_iso()}) \
            .eq("user_id", user_id).is_("email_confirmed_at", "null").execute()
        drop_profile(user_id)
        cache_drop("dash:")
        announce_registration(user_id)
    except Exception:
        current_app.logger.exception("Could not record the email confirmation")


_confirm_sync = {"at": 0.0}


def _sync_confirmations_now(limit=8):
    admin = get_admin_client()
    waiting = (
        admin.table("users").select("user_id, email_confirmed_at")
        .eq("status", STATUS_PENDING).is_("admin_notified_at", "null")
        .order("created_at", desc=True).limit(limit).execute()
    ).data or []
    for row in waiting:
        if row.get("email_confirmed_at"):
            announce_registration(row["user_id"])
            continue
        when = auth_confirmed_at(row["user_id"])
        if when:
            mark_email_confirmed(row["user_id"], when)


def sync_email_confirmations(force=False, background=False):
    """Find registrations whose email link was opened and tell the administrators about them.
    Runs at most once a minute (every 5 seconds when forced, e.g. right after someone confirms)."""
    if time.time() - _confirm_sync["at"] < (5 if force else 60):
        return
    _confirm_sync["at"] = time.time()
    if not background:
        try:
            _sync_confirmations_now()
        except Exception:
            current_app.logger.exception("Checking email confirmations failed")
        return
    app = current_app._get_current_object()

    def work():
        with app.app_context():
            try:
                _sync_confirmations_now()
            except Exception:
                app.logger.exception("Checking email confirmations failed")
    threading.Thread(target=work, daemon=True).start()


def resend_confirmation_email(email):
    """Someone tried to log in before confirming their email: send a fresh link (a few per hour at most).
    Returns the message to show on the login page."""
    if not email:
        return "Please confirm your email first. Check your inbox for the confirmation link."
    key = f"resend:{email.lower()}"
    if rate_blocked(key, 3, 3600):
        return ("Your email is not confirmed yet. A new link was sent recently. Please check your inbox "
                "and spam folder, or try again in a little while.")
    try:
        options = {}
        url = safe_app_url("email_confirmed")
        if url:
            options["email_redirect_to"] = url
        get_supabase().auth.resend({"type": "signup", "email": email, "options": options})
        rate_hit(key)
        return (f"Your email is not confirmed yet, so we sent a new confirmation link to {mask_email(email)}. "
                "Open it first (links expire quickly). Your request goes to an administrator only after that.")
    except Exception:
        current_app.logger.exception("Could not resend the confirmation email")
        return "Please confirm your email first. We could not send a new link right now, please try again in a few minutes."


def is_read_only_admin(profile):
    return role_of(profile) == ROLE_ADMIN and not is_main_admin(profile)


def delete_for_recovery(profile, via):
    uid = profile["user_id"]
    db = get_admin_client()
    changed = db.table("users").update({
        "status": STATUS_DELETED, "deleted_at": now_iso(), "deleted_via": via,
        "previous_status": status_of(profile), "session_version": str(uuid.uuid4()),
        "last_seen_at": None,
    }).eq("user_id", uid).neq("status", STATUS_DELETED).execute().data
    if not changed:
        raise ValueError("Account was already deleted.")
    drop_profile(uid)
    db.table("login_sessions").delete().eq("user_id", uid).execute()
    burn_tokens(uid)
    cache_drop("dash:")

def recovery_available(profile, via):
    when = parse_ts(profile.get("deleted_at"))
    return bool(when and status_of(profile) == STATUS_DELETED and profile.get("deleted_via") == via
                and when > datetime.now(timezone.utc) - timedelta(days=30))

def recover_deleted(profile, via):
    if not recovery_available(profile, via):
        return False
    uid = profile["user_id"]
    status = STATUS_PENDING if via == "OWNER" else profile.get("previous_status") or STATUS_PENDING
    result = get_admin_client().table("users").update({
        "status": status, "deleted_at": None, "deleted_via": None, "previous_status": None,
        "session_version": str(uuid.uuid4()),
    }).eq("user_id", uid).eq("status", STATUS_DELETED).eq("deleted_via", via) \
        .eq("deleted_at", profile["deleted_at"]).gt("deleted_at", (
            datetime.now(timezone.utc) - timedelta(days=30)).isoformat()).execute()
    drop_profile(uid)
    cache_drop("dash:")
    return bool(result.data)

_banner_cache = {"at": 0.0, "rows": []}


def active_announcements():
    """Notices to show at the top of every page (cached for 30 seconds)."""
    if time.time() - _banner_cache["at"] < 30:
        return _banner_cache["rows"]
    rows = []
    try:
        rows = (
            get_admin_client().table("announcements").select("*")
            .eq("is_active", True).lte("starts_at", now_iso())
            .order("created_at", desc=True).limit(10).execute()
        ).data or []
        rows = [r for r in rows if not r.get("ends_at") or (parse_ts(r["ends_at"]) and
                parse_ts(r["ends_at"]) >= datetime.now(timezone.utc))]
    except Exception:
        current_app.logger.exception("Could not load announcements")
    _banner_cache.update(at=time.time(), rows=rows)
    return rows


def clear_banner_cache():
    _banner_cache["at"] = 0.0

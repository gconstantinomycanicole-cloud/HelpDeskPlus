"""Account pages: profile, change password (confirmed by email), notifications."""
import re
import threading

from flask import (
    Blueprint, current_app, flash, g, redirect, render_template, request,
    session, url_for,
)

from core import *  # noqa: F401,F403

bp = Blueprint("account", __name__)


def db():
    return get_admin_client()


def split_full_name(full):
    """Best-effort split for accounts created before names were stored in parts."""
    m = re.match(r"^(.+?) ([A-Za-z])\. (.+)$", full or "")
    if m:
        return m.group(1), m.group(2).upper(), m.group(3)
    parts = (full or "").split()
    if len(parts) >= 2:
        return parts[0], "", " ".join(parts[1:])
    return full or "", "", ""


# ------------------------------------------------------------------ #
#  Profile Settings (edit profile -> save changes)                   #
# ------------------------------------------------------------------ #
@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    me = g.profile
    uid = me["user_id"]
    is_student = bool(me.get("year_level")) or (me.get("user_type") or "") == "STUDENT"
    needs_department = (me.get("user_type") or "") in ("STUDENT", "FACULTY", "STAFF")
    errors = {}

    first, mi, last = (me.get("first_name"), me.get("middle_initial"), me.get("surname"))
    if not (first and last):
        first, mi, last = split_full_name(me.get("full_name"))
    year_key = next((k for k, v in YEAR_LEVELS.items() if v == me.get("year_level")), "")
    values = {
        "first_name": first, "middle_initial": mi or "", "surname": last,
        "no_middle": not mi, "phone": me.get("phone") or "",
        "department": me.get("department") or "", "year_level": year_key,
    }

    if request.method == "POST":
        f = request.form
        values, full_name = parse_name(f, errors)
        phone_raw = f.get("phone", "")
        phone, phone_err = normalize_phone(phone_raw)
        if phone_err:
            errors["phone"] = phone_err
        department = title_phrase(f.get("department", ""))
        year = f.get("year_level", "")
        values.update(phone=phone_raw, department=department, year_level=year)

        if needs_department or department:
            if not department:
                errors["department"] = "Please enter your college, department or office."
            elif not DEPT_RE.match(department):
                errors["department"] = "Use letters, numbers and basic punctuation (2-80 characters)."
        if is_student and year not in YEAR_LEVELS:
            errors["year_level"] = "Select your year level."

        if not errors:
            try:
                updates = {
                    "full_name": full_name, "first_name": values["first_name"],
                    "middle_initial": values["middle_initial"] or None,
                    "surname": values["surname"], "phone": phone,
                    "department": department or None,
                }
                if is_student:
                    updates["year_level"] = YEAR_LEVELS[year]
                db().table("users").update(updates).eq("user_id", uid).execute()
                drop_profile(uid)
                audit(uid, "PROFILE_UPDATED", "user", uid)
                flash("Your profile was updated.", "success")
                return redirect(url_for("account.profile"))
            except Exception:
                current_app.logger.exception("Profile update failed")
                errors["form"] = "Could not save your changes. Please try again."

    return render_template(
        "profile.html", profile=me, errors=errors, values=values, is_student=is_student,
        needs_department=needs_department, year_levels=YEAR_LEVELS,
        masked_email=mask_email(me.get("email")), role=role_of(me),
    )


# ------------------------------------------------------------------ #
#  Change password: current password -> email link -> new password   #
# ------------------------------------------------------------------ #
@bp.route("/account/password", methods=["GET", "POST"])
@login_required
def password():
    me = g.profile
    uid = me["user_id"]
    errors = {}

    if request.method == "POST":
        current = request.form.get("current_password", "")
        key = f"chgpw:{uid}"
        if not current:
            errors["current_password"] = "Please enter your current password."
        elif rate_blocked(key, 5, 600):
            errors["form"] = "Too many attempts. Please wait a few minutes."
        else:
            try:
                get_supabase().auth.sign_in_with_password(
                    {"email": me["email"], "password": current}
                )
            except Exception:
                rate_hit(key)
                errors["current_password"] = "That password is not correct."

        if not errors:
            try:
                token = create_reset_token(uid, "CHANGE")
                if token is None:
                    errors["form"] = ("Too many emails were requested. "
                                      "Please wait an hour and try again.")
                else:
                    result = mailer.send_change_confirmation(
                        me["email"], me.get("full_name") or me.get("username"),
                        app_url("account.confirm_password", token=token),
                        RESET_TOKEN_MINUTES, allow_console=current_app.debug,
                    )
                    if result == "failed":
                        errors["form"] = ("We couldn't send the email right now. "
                                          "Please try again later.")
                    else:
                        rate_reset(key)
                        flash(f"We sent a confirmation link to {mask_email(me['email'])}. "
                              f"Open it within {RESET_TOKEN_MINUTES} minutes to choose "
                              f"your new password.", "success")
                        return redirect(url_for("account.profile"))
            except EmailLinkError:
                errors["form"] = ("Email links are not set up on this server yet "
                                  "(APP_BASE_URL is missing). Please contact the administrator.")
            except Exception:
                current_app.logger.exception("Password change request failed")
                errors["form"] = "Something went wrong. Please try again."

    return render_template(
        "change_password.html", errors=errors, masked_email=mask_email(me.get("email")),
        minutes=RESET_TOKEN_MINUTES,
    )


@bp.route("/account/password/confirm/<token>", methods=["GET", "POST"])
def confirm_password(token):
    """Opened from the email link. No login needed: the link itself proves
    access to the account's email address."""
    try:
        record = find_valid_token(token, "CHANGE")
    except Exception:
        current_app.logger.exception("Token lookup failed")
        record = None
    if not record:
        return render_template(
            "forgot_password.html", step="invalid", errors={}, values={},
            retry_url=url_for("account.password"),
        ), 400

    errors = {}
    if request.method == "POST":
        new_password = validate_new_password(request.form, errors)
        if not errors:
            error, emailed = change_password(record["user_id"], new_password, "account_settings")
            if error:
                errors["password"] = error
            else:
                try:
                    burn_tokens(record["user_id"])
                except Exception:
                    current_app.logger.exception("Could not close tokens")
                flash("Password updated" + (" and a confirmation email was sent. " if emailed else ". ")
                      + ("" if session.get("user_id") == record["user_id"] else "You can now log in."),
                      "success")
                if session.get("user_id") == record["user_id"]:
                    return redirect(url_for("account.profile"))
                return redirect(url_for("login"))

    return render_template("forgot_password.html", step="reset", errors=errors, values={})


# ------------------------------------------------------------------ #
#  Notifications                                                     #
# ------------------------------------------------------------------ #
@bp.route("/notifications")
@login_required
def notifications():
    rows = (
        db().table("notifications").select("*")
        .eq("user_id", g.profile["user_id"])
        .order("created_at", desc=True).limit(60).execute()
    ).data or []
    return render_template("notifications.html", rows=rows)


@bp.route("/notifications/read-all", methods=["POST"])
@login_required
def read_all():
    db().table("notifications").update({"read_at": now_iso()}) \
        .eq("user_id", g.profile["user_id"]).is_("read_at", "null").execute()
    drop_unread(g.profile["user_id"])
    return redirect(url_for("account.notifications"))


@bp.route("/notifications/<int:notification_id>/open")
@login_required
def open_notification(notification_id):
    rows = (
        db().table("notifications").select("notification_id, ticket_id")
        .eq("notification_id", notification_id)
        .eq("user_id", g.profile["user_id"]).limit(1).execute()
    ).data or []
    if not rows:
        return redirect(url_for("account.notifications"))
    db().table("notifications").update({"read_at": now_iso()}) \
        .eq("notification_id", notification_id).execute()
    drop_unread(g.profile["user_id"])
    if rows[0].get("ticket_id"):
        return redirect(url_for("tickets.detail", ticket_id=rows[0]["ticket_id"]))
    return redirect(url_for("account.notifications"))


# ------------------------------------------------------------------ #
#  IT staff: on duty / away (away = no automatic assignments)        #
# ------------------------------------------------------------------ #
@bp.route("/account/availability", methods=["POST"])
@role_required(ROLE_STAFF)
@guarded
def availability():
    now_available = not bool(g.profile.get("is_available", True))
    db().table("users").update({"is_available": now_available}).eq("user_id", g.profile["user_id"]).execute()
    drop_profile(g.profile["user_id"])
    flash("You are on duty. New tickets can be assigned to you." if now_available else
          "You are away. New tickets will not be assigned to you automatically.", "success")
    return redirect(safe_next(request.form.get("next"), url_for("dashboard")))


# ------------------------------------------------------------------ #
#  Delete my account (Data Privacy Act: right to erasure)            #
# ------------------------------------------------------------------ #
@bp.route("/account/delete", methods=["POST"])
@login_required
@guarded
def delete_account():
    """Personal details are erased. Ticket records stay (without the person's name)
    so the school keeps its service history."""
    me = g.profile
    uid = me["user_id"]
    role = role_of(me)
    back = redirect(url_for("account.profile"))

    if role == ROLE_ADMIN:
        flash("Administrator accounts must be removed by another administrator.", "error")
        return back
    if request.form.get("confirm_text", "").strip().upper() != "DELETE":
        flash("Type DELETE in the box to confirm.", "error")
        return back
    key = f"delacct:{uid}"
    if rate_blocked(key, 5, 600):
        flash("Too many attempts. Please wait a few minutes.", "error")
        return back
    try:
        get_supabase().auth.sign_in_with_password(
            {"email": me["email"], "password": request.form.get("current_password", "")})
    except Exception:
        rate_hit(key)
        flash("That password is not correct.", "error")
        return back

    column = "requester_id" if role == ROLE_REQUESTER else "assigned_staff_id"
    blocking = (
        db().table("tickets").select("ticket_id").eq(column, uid)
        .in_("status", list(ACTIVE_STATUSES)).limit(1).execute()
    ).data or []
    if blocking:
        flash("You still have unfinished tickets. Close or resolve them first, then delete your account.", "error")
        return back

    old_email, old_name = me["email"], me.get("full_name") or "there"
    short = uid.replace("-", "")[:8]
    get_admin_client().auth.admin.update_user_by_id(uid, {
        "email": f"deleted-{short}@deleted.invalid",
        "password": secrets.token_urlsafe(40),
        "ban_duration": "876000h",
    })
    db().table("users").update({
        "full_name": "Deleted User", "first_name": None, "middle_initial": None, "surname": None,
        "username": f"deleted_{short}", "email": f"deleted-{short}@deleted.invalid",
        "phone": None, "id_number": None, "department": None, "year_level": None,
        "status": STATUS_DELETED, "deleted_at": now_iso(), "is_available": False,
    }).eq("user_id", uid).execute()
    for table, col in (("security_answers", "user_id"), ("password_reset_tokens", "user_id"),
                       ("notifications", "user_id"), ("staff_skills", "staff_id")):
        try:
            db().table(table).delete().eq(col, uid).execute()
        except Exception:
            current_app.logger.exception("Could not clean %s", table)
    drop_profile(uid)
    cache_drop("dash:")
    audit(uid, "ACCOUNT_DELETED", "user", uid)
    threading.Thread(target=mailer.send_notice, args=(
        old_email, "Your HelpDesk+ account was deleted", "Account deleted", old_name,
        "Your HelpDesk+ account and personal details were deleted as you asked. Ticket records are "
        "kept without your name so the school keeps its service history.", "", current_app.debug),
        daemon=True).start()
    session.clear()
    flash("Your account was deleted. Goodbye, and thank you for using HelpDesk+.", "success")
    return redirect(url_for("home"))

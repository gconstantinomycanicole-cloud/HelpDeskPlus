"""Administrator pages: users, categories, reports, settings, activity log."""
from calendar import monthrange
import csv
import io
import os
import re
import threading
from datetime import datetime, timedelta

from flask import (
    Blueprint, Response, abort, current_app, flash, g, redirect,
    render_template, request, session, url_for,
)

from core import *  # noqa: F401,F403

bp = Blueprint("admin", __name__, url_prefix="/admin")


def db():
    return get_admin_client()


def actor():
    return g.profile["user_id"]


# ------------------------------------------------------------------ #
#  Manage users: list, approve / reject / disable, export            #
# ------------------------------------------------------------------ #
@bp.route("/users")
@role_required(ROLE_ADMIN)
def users():
    return users_page()


@bp.get("/users/recovery-state")
@role_required(ROLE_ADMIN)
def recovery_state():
    # Poll only the recoverable rows on the administrator's current page.
    ids = [uid for uid in request.args.getlist("id") if re.fullmatch(r"[a-fA-F0-9-]{36}", uid)][:50]
    if not ids:
        return {"waiting": []}
    rows = (db().table("users").select("user_id,status,deleted_at,deleted_via")
            .in_("user_id", ids).execute().data or [])
    return {"waiting": [row["user_id"] for row in rows if recovery_available(row, "OWNER")]}


def account_list_visible(user):
    return (status_of(user) != STATUS_DELETED or user.get("deleted_via") != "ADMIN"
            or recovery_available(user, "ADMIN"))


def users_page():
    statuses = set(request.args.getlist("status")) & {STATUS_ACTIVE, STATUS_PENDING, STATUS_DISABLED, STATUS_REJECTED, STATUS_DELETED, "UNVERIFIED"}
    q = re.sub(r"[^\w .@-]", "", request.args.get("q", "")).strip()

    try:
        everyone = [u for u in fetch_users() if account_list_visible(u)]
    except Exception:
        current_app.logger.exception("User list failed")
        everyone = []
        flash("Could not load the user list.", "error")

    def awaiting_email(u):
        return status_of(u) == STATUS_PENDING and not u.get("email_confirmed_at")

    # account type: admins / ICT staff / users, and users by student / faculty / staff
    selected_kinds = set(request.args.getlist("kind"))
    kind_tests = {
        "admin": lambda u: role_of(u) == ROLE_ADMIN,
        "it": lambda u: role_of(u) == ROLE_STAFF,
        "user": lambda u: role_of(u) == ROLE_REQUESTER,
        "student": lambda u: role_of(u) == ROLE_REQUESTER and (u.get("user_type") or "").upper() == "STUDENT",
        "faculty": lambda u: role_of(u) == ROLE_REQUESTER and (u.get("user_type") or "").upper() == "FACULTY",
        "staff": lambda u: role_of(u) == ROLE_REQUESTER and (u.get("user_type") or "").upper() == "STAFF",
    }
    kinds = [("admin", "Admins"), ("it", "ICT Staff"), ("user", "Users"),
             ("student", "Students"), ("faculty", "Faculty"), ("staff", "Staff")]
    selected_kinds.intersection_update(kind_tests)
    for u in everyone:
        u["awaiting_email"] = awaiting_email(u)
    rows = [u for u in everyone if (not statuses or ("UNVERIFIED" if u["awaiting_email"] else status_of(u)) in statuses)
            and (not selected_kinds or any(kind_tests[k](u) for k in selected_kinds))]
    if q:
        needle = q.lower()
        rows = [
            u for u in rows
            if needle in (u.get("full_name") or "").lower()
            or needle in (u.get("username") or "").lower()
            or needle in (u.get("email") or "").lower()
            or needle in (u.get("id_number") or "").lower()
        ]
    return render_template("admin_users.html", users=rows, statuses=statuses, q=q,
                           selected_kinds=selected_kinds, kinds=kinds)



@bp.route("/users/export.csv")
@role_required(ROLE_ADMIN)
def users_export():
    out = io.StringIO()
    out.write("\ufeff")  # lets Excel read accents correctly
    writer = csv.writer(out)
    writer.writerow(["Full name", "Username", "Email", "Role", "Type", "ID number",
                     "Department / Program", "Year level", "Status", "Registered"])
    for u in fetch_users():
        if not account_list_visible(u):
            continue
        writer.writerow([csv_safe(x) for x in (
            u.get("full_name"), u.get("username"), u.get("email"), role_of(u),
            role_label(u), u.get("id_number"), u.get("department"), u.get("year_level"),
            status_of(u), fmt_dt(u.get("created_at")),
        )])
    audit(actor(), "USERS_EXPORTED", "report")
    return Response(out.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": "attachment; filename=helpdesk-users.csv"})


@bp.route("/users/<user_id>/status", methods=["POST"])
@role_required(ROLE_ADMIN)
def set_status(user_id):
    new_status = request.form.get("status", "").upper()
    target = safe_next(request.form.get("next"), url_for("admin.users"))

    if new_status not in (STATUS_ACTIVE, STATUS_REJECTED, STATUS_DISABLED):
        flash("Invalid status.", "error")
    elif user_id == session.get("user_id"):
        flash("You can't change the status of your own account.", "error")
    else:
        try:
            person = load_profile(user_id, fresh=True)
            if not person:
                flash("Account not found. Reload the user list.", "error")
                return redirect(target)
            previous_status = status_of(person)
            if previous_status == new_status:
                flash("The account already has this status.", "info")
                return redirect(target)
            if previous_status == STATUS_DELETED:
                flash("This account is deleted. Use the applicable 30-day restoration process.", "error")
                return redirect(target)
            if person and is_main_admin(person) and new_status != STATUS_ACTIVE:
                flash("The main administrator account cannot be disabled or rejected.", "error")
                return redirect(target)
            if (person and new_status == STATUS_ACTIVE and not person.get("email_confirmed_at")
                    and status_of(person) in (STATUS_PENDING, STATUS_REJECTED)):
                # an account can only be approved after its owner opened the confirmation link
                when = None
                try:
                    when = auth_confirmed_at(user_id)
                except Exception:
                    current_app.logger.exception("Could not check the email confirmation")
                if not when:
                    flash("This person has not confirmed their email yet, so the account cannot be approved. "
                          "They get a new confirmation link when they try to log in.", "error")
                    return redirect(target)
                mark_email_confirmed(user_id, when)
                person = load_profile(user_id)
            updates = {"status": new_status}
            if new_status == STATUS_ACTIVE and person and status_of(person) in (
                    STATUS_PENDING, STATUS_REJECTED):
                updates.update(approved_by=actor(), approved_at=now_iso())
            updated = db().table("users").update(updates).eq("user_id", user_id) \
                .eq("status", previous_status).execute()
            if not updated.data:
                flash("This account changed. Reload the user list.", "error")
                return redirect(target)
            drop_profile(user_id)
            cache_drop("dash:")
            audit(actor(), f"USER_{new_status}", "user", user_id,
                  user=(person or {}).get("username"))

            enabled = previous_status == STATUS_DISABLED and new_status == STATUS_ACTIVE
            if enabled:
                email_event(person, "Your HelpDesk+ account has been enabled",
                            "Your account has been enabled",
                            "An administrator has enabled your account. You can now log in again.",
                            "login", kind="account")
            elif new_status == STATUS_ACTIVE:
                email_event(person, "Your HelpDesk+ account was approved",
                            "Your account is approved",
                            "Good news! An administrator approved your account. "
                            "You can now log in and submit ICT tickets.", "login", kind="account")
            elif person and new_status == STATUS_REJECTED:
                email_event(person, "Your HelpDesk+ registration",
                            "Registration not approved",
                            "Your registration was not approved. Please visit the "
                            "ICT office if you think this is a mistake.", kind="account")
            flash({
                STATUS_ACTIVE: ("Account enabled. The user can now log in again." if enabled else
                                "Account approved. The user can now log in."),
                STATUS_REJECTED: "Registration rejected.",
                STATUS_DISABLED: "Account disabled.",
            }[new_status], "success")
        except Exception:
            current_app.logger.exception("Status update failed")
            flash("Could not update the account. Please try again.", "error")
    return redirect(target)


# ------------------------------------------------------------------ #
#  Edit a user                                                       #
# ------------------------------------------------------------------ #
@bp.route("/users/<user_id>/edit", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def user_edit(user_id):
    person = load_profile(user_id, fresh=True)
    if not person:
        abort(404)
    if status_of(person) == STATUS_PENDING:
        flash("This account is awaiting approval and cannot be edited yet.", "info")
        return redirect(url_for("admin.users", q=person.get("username")))
    if status_of(person) == STATUS_DELETED:
        if request.method == "GET" and recovery_available(person, "ADMIN"):
            return render_template("deleted_profile.html", person=person)
        flash("This account was deleted by an administrator." if person.get("deleted_via") == "ADMIN" else "This account was deleted by its owner, so it can no longer be viewed or edited.", "info")
        return redirect(url_for("admin.users"))
    if request.method == "POST" and is_main_admin(person) and user_id != session.get("user_id"):
        flash("The main administrator account can only be edited by its owner.", "error")
        return redirect(url_for("admin.users"))
    is_self = user_id == session.get("user_id")
    is_student = bool(person.get("year_level")) or (person.get("user_type") or "") == "STUDENT"
    errors = {}
    all_categories = list_categories()
    skills = {r["category_id"] for r in (
        db().table("staff_skills").select("category_id").eq("staff_id", user_id).execute().data or [])}
    if request.method == "POST":
        skills = {int(x) for x in request.form.getlist("skills") if x.isdigit()}

    from account import split_full_name
    first, last = person.get("first_name"), person.get("surname")
    middle = person.get("middle_name")
    if not (first and last):
        first, initial, last = split_full_name(person.get("full_name"))
        middle = middle or (initial + "." if initial else "")
    year_key = next((k for k, v in YEAR_LEVELS.items() if v == person.get("year_level")), "")
    values = {
        "first_name": first, "middle_name": middle or "", "surname": last, "no_middle": not middle,
        "id_number": person.get("id_number") or "",
        "department": person.get("department") or "", "year_level": year_key,
        "role": role_of(person),
    }

    if request.method == "POST":
        f = request.form
        values, full_name = parse_name(f, errors)
        id_number = f.get("id_number", "").strip().upper()
        department = selected_affiliation(f, "STUDENT" if is_student else person.get("user_type"), "department", errors, existing=person.get("department") or "", required=False)
        year = f.get("year_level", "")
        role = role_of(person) if is_self else f.get("role", "").upper()
        values.update(id_number=id_number, department=department,
                      year_level=year, role=role)

        if role not in (ROLE_REQUESTER, ROLE_STAFF, ROLE_ADMIN):
            errors["role"] = "Choose a role."
        if id_number and not is_student and id_number != person.get("id_number") and not valid_employee_id(id_number):
            errors["id_number"] = "Use an employee ID with a digit and at most two internal hyphens."
        elif id_number and not ID_RE.match(id_number):
            errors["id_number"] = "3-20 characters: letters, numbers and hyphens only."
        elif id_number and not re.search(r"[0-9]", id_number):
            errors["id_number"] = "The ID must include at least one number, e.g. 2024-00123."
        if is_student and year and year not in YEAR_LEVELS:
            errors["year_level"] = "Select a year level."

        if not errors and id_number:
            try:
                clash = find_by_id_number(id_number)
                if clash and clash["user_id"] != user_id:
                    errors["id_number"] = "This ID belongs to another account."
            except Exception:
                current_app.logger.exception("ID check failed")

        if not errors:
            try:
                updates = {
                    "full_name": full_name, "first_name": values["first_name"],
                    "middle_name": values["middle_name"],
                    "surname": values["surname"],
                    "id_number": id_number or None, "department": department or None,
                    "role": role,
                }
                if is_student and year:
                    updates["year_level"] = YEAR_LEVELS[year]
                if role == ROLE_STAFF:
                    updates["user_type"] = "ICT_STAFF"
                elif role_of(person) == ROLE_STAFF and (person.get("user_type") == "ICT_STAFF"):
                    updates["user_type"] = "STAFF"
                changed = db().table("users").update(updates).eq("user_id", user_id).eq("status", status_of(person)).execute()
                if not changed.data:
                    flash("The account changed. Reload the account list.", "error")
                    return redirect(url_for("admin.users"))
                drop_profile(user_id)
                cache_drop("dash:")
                db().table("staff_skills").delete().eq("staff_id", user_id).execute()
                if role == ROLE_STAFF and skills:
                    valid = {c["category_id"] for c in all_categories}
                    db().table("staff_skills").insert(
                        [{"staff_id": user_id, "category_id": c} for c in skills if c in valid]).execute()
                audit(actor(), "USER_EDITED", "user", user_id,
                      user=person.get("username"), role=role)
                flash("Account saved.", "success")
                return redirect(url_for("admin.users"))
            except Exception:
                current_app.logger.exception("User edit failed")
                errors["form"] = "Could not save. Check that the ID is not used by someone else."

    return render_template(
        "admin_user_edit.html", person=person, errors=errors, values=values,
        is_self=is_self, is_student=is_student, year_levels=YEAR_LEVELS,
        all_categories=all_categories, skills=skills,
    )


@bp.route("/users/<user_id>/restore", methods=["POST"])
@role_required(ROLE_ADMIN)
def user_restore(user_id):
    person = load_profile(user_id, fresh=True)
    if not person or not recover_deleted(person, "ADMIN"):
        flash("This account is outside the administrator restoration window.", "error")
    else:
        audit(actor(), "ACCOUNT_RESTORED", "user", user_id)
        email_event(person, "Your HelpDesk+ account has been restored",
                    "Your account has been restored",
                    "An administrator has restored your HelpDesk+ account to its previous status. "
                    "If you have questions about your account, please visit the ICT Office.",
                    "login", kind="account")
        flash("Account restored to its previous status.", "success")
    return redirect(url_for("admin.users"))

@bp.route("/users/<user_id>/delete", methods=["POST"])
@role_required(ROLE_ADMIN)
@guarded
def user_delete(user_id):
    """An administrator deletes another account. Personal details are erased, ticket records stay
    without the person's name. Admin accounts can only be deleted by another admin, and the
    main administrator cannot be deleted at all."""
    back = redirect(safe_next(request.form.get("next"), url_for("admin.users")))
    person = load_profile(user_id)
    if not person:
        abort(404)
    if user_id == session.get("user_id"):
        flash("You cannot delete your own account here. Ask another administrator to remove it.", "error")
        return back
    if status_of(person) == STATUS_DELETED:
        flash("This account is already deleted.", "info")
        return back
    if is_main_admin(person):
        flash("The main administrator account cannot be deleted.", "error")
        return back

    role = role_of(person)
    if role == ROLE_REQUESTER:
        blocking = (
            db().table("tickets").select("ticket_id").eq("requester_id", user_id)
            .in_("status", list(ACTIVE_STATUSES)).limit(1).execute()
        ).data or []
        if blocking:
            flash("This person still has unfinished tickets. Resolve or close them first, then delete the account.", "error")
            return back

    released = 0
    if role in (ROLE_STAFF, ROLE_ADMIN):
        # their unfinished tickets go back to the queue so nothing is left without an owner
        mine = (
            db().table("tickets").select("ticket_id, status").eq("assigned_staff_id", user_id)
            .in_("status", list(ACTIVE_STATUSES)).limit(500).execute()
        ).data or []
        for t in mine:
            db().table("tickets").update({"assigned_staff_id": None, "status": "OPEN"}) \
                .eq("ticket_id", t["ticket_id"]).execute()
            record_history(t["ticket_id"], actor(), "STATUS_CHANGE", t["status"], "OPEN",
                           "Returned to the queue because the technician's account was removed")
            released += 1

    old_email, old_name = person["email"], person.get("full_name") or "there"
    delete_for_recovery(person, "ADMIN")
    audit(actor(), "ACCOUNT_DELETED_BY_ADMIN", "user", user_id, role=role, tickets_returned=released)
    if released:
        maybe_assign_waiting(force=True)
    threading.Thread(target=mailer.send_notice, args=(
        old_email, "Your HelpDesk+ account was deleted", "Account deleted", old_name,
        "Your account was deleted by an administrator. An administrator can restore it within 30 days.",
        "", current_app.debug), daemon=True).start()
    flash("Account deleted." + (f" {released} unfinished ticket(s) went back to the queue." if released else ""),
          "success")
    return back


# ------------------------------------------------------------------ #
#  Office hours, holidays and who is online                          #
# ------------------------------------------------------------------ #
@bp.route("/hours", methods=["GET", "POST"])
@role_required(ROLE_ADMIN, ROLE_STAFF)
def hours():
    if request.method == "POST" and role_of(g.profile) != ROLE_ADMIN:
        abort(403)
    errors = {}
    days, start, end = office_config()
    values = {"days": days, "start": start.strftime("%H:%M"), "end": end.strftime("%H:%M"),
              "reply": setting_on("after_hours_reply")}

    if request.method == "POST":
        f = request.form
        picked = {int(x) for x in f.getlist("days") if x.isdigit() and 1 <= int(x) <= 7}
        def clock_value(key):
            hour, minute = f.get(key + "_hour", ""), f.get(key + "_minute", "")
            if not (re.fullmatch("[0-9]{1,2}", hour) and re.fullmatch("[0-9]{1,2}", minute)):
                return ""
            return f"{int(hour):02}:{int(minute):02}"
        start_value, end_value = clock_value("start"), clock_value("end")
        open_t = parse_clock(start_value, None)
        close_t = parse_clock(end_value, None)
        values = {"days": picked, "start": start_value, "end": end_value,
                  "reply": f.get("reply") == "on"}
        if not picked:
            errors["days"] = "Choose at least one working day."
        if open_t is None:
            errors["start"] = "Enter the opening time."
        if close_t is None:
            errors["end"] = "Enter the closing time."
        if open_t is not None and close_t is not None and close_t <= open_t:
            errors["end"] = "Closing time must be later than the opening time."
        if not errors:
            try:
                save_settings({
                    "office_days": ",".join(str(d) for d in sorted(picked)),
                    "office_start": open_t.strftime("%H:%M"), "office_end": close_t.strftime("%H:%M"),
                    "after_hours_reply": "true" if values["reply"] else "false",
                }, actor())
                audit(actor(), "OFFICE_HOURS_UPDATED", "settings", None,
                      days=",".join(str(d) for d in sorted(picked)),
                      opens=open_t.strftime("%H:%M"), closes=close_t.strftime("%H:%M"))
                flash("Office hours saved. New tickets use them from now on.", "success")
                return redirect(url_for("admin.hours"))
            except Exception:
                current_app.logger.exception("Saving office hours failed")
                errors["form"] = "Could not save the office hours."

    # the team: who is on duty, who is online right now
    people = (
        db().table("users").select("user_id, full_name, username, email, role, is_available, on_break, break_requested_at, last_seen_at")
        .in_("role", [ROLE_STAFF, ROLE_ADMIN]).eq("status", STATUS_ACTIVE).execute()
    ).data or []
    busy = (
        db().table("tickets").select("assigned_staff_id")
        .in_("status", list(ACTIVE_STATUSES)).limit(5000).execute()
    ).data or []
    counts = {}
    for t in busy:
        counts[t["assigned_staff_id"]] = counts.get(t["assigned_staff_id"], 0) + 1
    open_now = is_open_at()
    team = []
    for p in people:
        online = is_online(p)
        if not online:
            duty = "Offline"
        elif p.get("on_break"):
            duty = "On break"
        elif p.get("break_requested_at"):
            duty = "Waiting for break"
        else:
            duty = "Online" if p.get("is_available") else "Away"
        team.append({"name": p.get("full_name") or p.get("username"), "role": p["role"], "online": online,
                     "seen": last_seen_text(p), "duty": duty, "open_tickets": counts.get(p["user_id"], 0),
                     "main": is_main_admin(p)})
    team.sort(key=lambda p: (not p["online"], p["role"] != ROLE_STAFF, (p["name"] or "").lower()))

    waiting = (
        db().table("tickets").select("ticket_id").eq("status", "OPEN")
        .is_("assigned_staff_id", "null").limit(500).execute()
    ).data or []
    today = datetime.now(local_tz()).date()
    closures = sorted((d, r) for d, r in office_closures().items() if d >= today)
    return render_template(
        "admin_hours.html", errors=errors, values=values, weekdays=WEEKDAY_NAMES, team=team,
        office=office_status(), waiting=len(waiting), closures=closures, tz=tz_label(),
        main_admin_set=any(p["main"] for p in team),
    )


@bp.route("/hours/closure", methods=["POST"])
@role_required(ROLE_ADMIN)
@guarded
def closure_add():
    raw = request.form.get("closure_date", "").strip()
    reason = request.form.get("reason", "")
    if reason and (not reason[0].isalpha() or not reason[0].isupper()):
        flash("Start the closed-day reason with a capital letter.", "error")
        return redirect(url_for("admin.hours"))
    try:
        day = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        flash("Choose a valid date for the closed day.", "error")
        return redirect(url_for("admin.hours"))
    if day < datetime.now(local_tz()).date():
        flash("Choose today or a later date.", "error")
    elif len(reason) > 80:
        flash("Please keep the reason under 80 characters.", "error")
    else:
        try:
            db().table("office_closures").upsert(
                {"closure_date": day.isoformat(), "reason": reason, "created_by": actor()},
                on_conflict="closure_date").execute()
        except Exception:
            current_app.logger.exception("Saving closed day failed")
            flash("Could not save the closed day. Check the date and try again.", "error")
            return redirect(url_for("admin.hours", _anchor="closed-days"))
        cache_drop("closures")
        audit(actor(), "OFFICE_CLOSURE_ADDED", "settings", day.isoformat(), reason=reason)
        flash(f"{day.strftime('%A, %b %d, %Y').replace(' 0', ' ')} is now a closed day.", "success")
    return redirect(url_for("admin.hours"))


@bp.route("/hours/closure/<day>/delete", methods=["POST"])
@role_required(ROLE_ADMIN)
@guarded
def closure_delete(day):
    try:
        parsed = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        abort(404)
    db().table("office_closures").delete().eq("closure_date", parsed.isoformat()).execute()
    cache_drop("closures")
    audit(actor(), "OFFICE_CLOSURE_REMOVED", "settings", parsed.isoformat())
    flash("Closed day removed.", "success")
    return redirect(url_for("admin.hours"))


@bp.route("/users/<user_id>/send-reset", methods=["POST"])
@role_required(ROLE_ADMIN)
def user_send_reset(user_id):
    person = load_profile(user_id)
    if not person:
        abort(404)
    if status_of(person) == STATUS_DELETED:
        flash("This account is deleted and cannot receive an administrator reset link.", "error")
        return redirect(url_for("admin.users"))
    try:
        token = create_reset_token(user_id)
        if token is None:
            flash("Too many reset emails were sent to this user. Try again later.", "error")
        else:
            result = mailer.send_reset_link(
                person["email"], person.get("full_name") or person.get("username"),
                app_url("reset_with_token", token=token), RESET_TOKEN_MINUTES,
                allow_console=current_app.debug,
            )
            if result == "failed":
                flash("The email could not be sent. Check the email settings.", "error")
            else:
                audit(actor(), "RESET_LINK_SENT", "user", user_id, user=person.get("username"))
                flash(f"A password reset link was emailed to {mask_email(person['email'])}.", "success")
    except EmailLinkError:
        flash("Email links are not set up yet (APP_BASE_URL is missing).", "error")
    except Exception:
        current_app.logger.exception("Admin reset link failed")
        flash("Something went wrong. Please try again.", "error")
    return redirect(url_for("admin.user_edit", user_id=user_id))


# ------------------------------------------------------------------ #
#  Create an ICT Staff account                                        #
# ------------------------------------------------------------------ #
@bp.route("/staff/new", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def staff_new():
    errors, values = {}, {}

    if request.method == "POST":
        f = request.form
        values, full_name = parse_name(f, errors, new_account=True)
        for key in ("first_name", "middle_name", "surname"):
            if values.get(key) and not all(c.isalpha() or c == " " for c in f.get(key,"")):
                errors[key] = "Use letters and spaces only."
        username = clean_username(f.get("username", ""))
        email = f.get("email", "").strip().lower()
        password = f.get("password", "")
        kind = f.get("user_type", "ICT_STAFF")
        employee_id = f.get("employee_id", "").strip().upper()
        affiliation = {}
        values["user_type"] = kind
        values.update({"username": username, "email": email, "employee_id": employee_id})
        if kind in USER_TYPES:
            details, affiliation = parse_affiliation(f, kind, errors)
            values.update(details)
            employee_id = affiliation.get("id_number", "")
        elif kind != "ICT_STAFF":
            errors["user_type"] = "Select an account type."
        elif f.get("employee_id","") != f.get("employee_id","").strip() or not valid_employee_id(employee_id):
            errors["employee_id"] = "Enter an employee ID with 3-20 letters, numbers or hyphens, including a number."

        if not username:
            errors["username"] = "Please enter a username."
        elif not NEW_USERNAME_RE.fullmatch(username):
            errors["username"] = USERNAME_RULE
        if f.get("email", "")[:1].isspace():
            errors["email"] = "Start your email address without a space."
        elif not email:
            errors["email"] = "Please enter an email address."
        elif not GMAIL_RE.fullmatch(email):
            errors["email"] = "Enter a valid Gmail address, e.g. name@gmail.com."
        if not password:
            errors["password"] = "Please set a temporary password."
        elif password_error(password):
            errors["password"] = password_error(password)

        if not errors:
            try:
                if find_by_id_number(employee_id):
                    errors["employee_id"] = "This ID is already registered."
                if find_user(username):
                    errors["username"] = "That username is already taken."
                if find_user(email):
                    errors["email"] = "This email is already registered."
            except Exception:
                current_app.logger.exception("Duplicate check failed")
                errors["form"] = "Could not verify the account details. Please try again."

        if not errors:
            uid = None
            try:
                created = get_admin_client().auth.admin.create_user({
                    "email": email, "password": password,
                    "email_confirm": True,   # no verification or approval needed
                    "user_metadata": {"full_name": full_name, "username": username},
                })
                uid = created.user.id
                save_profile(
                    uid,
                    {"role": ROLE_STAFF if kind == "ICT_STAFF" else ROLE_REQUESTER, "status": STATUS_ACTIVE, "user_type": kind, "id_number": employee_id, **affiliation,
                     "first_name": values["first_name"],
                     "middle_name": values["middle_name"] or None,
                     "surname": values["surname"],
                     "approved_by": actor(), "approved_at": now_iso()},
                    base={"full_name": full_name, "username": username, "email": email},
                )
                record_password(uid, password, "admin_created")
                audit(actor(), "STAFF_CREATED" if kind == "ICT_STAFF" else "USER_CREATED", "user", uid, user=username)
                flash(f"Account created for {full_name}. They can log in now "
                      f"with username \"{username}\" and the temporary password you set.",
                      "success")
                return redirect(url_for("admin.users"))
            except Exception as exc:
                current_app.logger.exception("Staff creation failed")
                if uid:
                    try:
                        get_admin_client().auth.admin.delete_user(uid)
                    except Exception:
                        current_app.logger.exception("Rollback failed")
                if "users_id_number" in str(exc):
                    errors["employee_id"] = "This ID is already registered."
                elif "users_username" in str(exc):
                    errors["username"] = "That username is already taken."
                else:
                    errors["form"] = ("Could not create the account. Check that the email "
                                      "is new and that the database setup (schema.sql) was run.")

    return render_template("admin_staff_new.html", values=values, errors=errors, year_levels=YEAR_LEVELS)


# ------------------------------------------------------------------ #
#  Manage categories                                                 #
# ------------------------------------------------------------------ #
@bp.route("/categories", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def categories():
    errors, values = {}, {}
    rows = list_categories(active_only=False)

    if request.method == "POST":
        name = re.sub(r"\b[^\W\d_]", lambda m: m[0].upper(), request.form.get("category_name", "").strip())
        desc = cap_first(request.form.get("description", ""))
        values = {"category_name": name, "description": desc}
        check_text(errors, "category_name", name, "category name", 2, 60)
        if not re.fullmatch(r"[A-Za-z]+(?:[ /]+[A-Za-z]+)*", name):
            errors["category_name"] = "Use letters, spaces and / only."
        if len(desc) > 200:
            errors["description"] = "Please keep it under 200 characters."
        if not errors and any(c["category_name"].lower() == name.lower() for c in rows):
            errors["category_name"] = "That category already exists."
        if not errors:
            try:
                db().table("categories").insert(
                    {"category_name": name, "description": desc or None}).execute()
                cache_drop("cats:")
                audit(actor(), "CATEGORY_CREATED", "category", name)
                flash(f"Category \"{name}\" added.", "success")
                return redirect(url_for("tickets.queue", _anchor="ticket-categories"))
            except Exception:
                current_app.logger.exception("Category creation failed")
                errors["form"] = "Could not add the category."
    if errors:
        from tickets import render_list
        return render_list("queue", "Tickets", "Review and assign tickets.", category_errors=errors, category_values=values)
    return redirect(url_for("tickets.queue", _anchor="ticket-categories"))


@bp.route("/categories/<int:category_id>", methods=["POST"])
@role_required(ROLE_ADMIN)
def category_update(category_id):
    name = re.sub(r"\b[^\W\d_]", lambda m: m[0].upper(), request.form.get("category_name", "").strip())
    desc = cap_first(request.form.get("description", ""))
    active = request.form.get("is_active") == "on"
    rows = list_categories(active_only=False)
    errors = {}
    check_text(errors, "n", name, "category name", 2, 60)
    if not re.fullmatch(r"[A-Za-z]+(?:[ /]+[A-Za-z]+)*", name):
        errors["n"] = "Use letters, spaces and / only."
    if len(desc) > 200:
        errors["d"] = "too long"
    if any(c["category_name"].lower() == name.lower() and c["category_id"] != category_id for c in rows):
        errors["n"] = "duplicate"
    if errors:
        flash("Could not save: use a unique name of 2-60 characters and a description under 200.", "error")
    else:
        try:
            db().table("categories").update(
                {"category_name": name, "description": desc or None, "is_active": active}
            ).eq("category_id", category_id).execute()
            cache_drop("cats:")
            audit(actor(), "CATEGORY_UPDATED", "category", category_id,
                  name=name, active=active)
            flash("Category saved.", "success")
        except Exception:
            current_app.logger.exception("Category update failed")
            flash("Could not save the category.", "error")
    return redirect(url_for("tickets.queue", _anchor="ticket-categories"))


# ------------------------------------------------------------------ #
#  Reports (view, print, PDF, CSV)                                   #
# ------------------------------------------------------------------ #
REPORT_COLS = (
    "ticket_number, title, status, priority, category_name, location, requester_name, "
    "requester_type, staff_name, assigned_staff_id, created_at, due_at, response_due_at, "
    "first_response_at, resolved_at, closed_at, rating, is_overdue, resolution_notes, "
    "asset_tag, asset_name, source"
)


def report_range():
    tz = local_tz()
    today = datetime.now(tz).date()

    def read(name, fallback):
        try:
            return datetime.strptime(request.args.get(name, ""), "%Y-%m-%d").date()
        except ValueError:
            return fallback
    end = read("to", today)
    start = read("from", end - timedelta(days=29))
    if start > end:
        start, end = end, start
    if (end - start).days > 366:
        start = end - timedelta(days=366)
    lo = datetime(start.year, start.month, start.day, tzinfo=tz)
    hi = datetime(end.year, end.month, end.day, tzinfo=tz) + timedelta(days=1)
    return start, end, lo.isoformat(), hi.isoformat()


def load_report_rows(lo, hi):
    return (
        db().table("ticket_details").select(REPORT_COLS)
        .gte("created_at", lo).lt("created_at", hi)
        .order("created_at", desc=True).limit(5000).execute()
    ).data or []


def average(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def on_time(rows, done_key, due_key):
    pool = [r for r in rows if r.get(done_key) and r.get(due_key)]
    met = [r for r in pool if parse_ts(r[done_key]) and parse_ts(r[due_key])
           and parse_ts(r[done_key]) <= parse_ts(r[due_key])]
    return round(100 * len(met) / len(pool)) if pool else None


def compute_report(rows, start=None, end=None):
    total = len(rows)
    by_status = {s: sum(1 for r in rows if r["status"] == s) for s in TICKET_STATUSES}
    by_priority = {p: sum(1 for r in rows if r["priority"] == p) for p in PRIORITIES}
    cats = {}
    for r in rows:
        cats[r["category_name"]] = cats.get(r["category_name"], 0) + 1

    resolved = [r for r in rows if r.get("resolved_at")]
    ratings = [r["rating"] for r in rows if r.get("rating")]

    staff = {}
    for r in rows:
        if not r.get("staff_name"):
            continue
        s = staff.setdefault(r["staff_name"], {"assigned": 0, "resolved": 0, "hours": [], "ratings": []})
        s["assigned"] += 1
        if r.get("resolved_at"):
            s["resolved"] += 1
            s["hours"].append(hours_between(r["created_at"], r["resolved_at"]))
        if r.get("rating"):
            s["ratings"].append(r["rating"])

    places, assets = {}, {}
    for r in rows:
        key = (r.get("location") or "").strip().lower()
        if key:
            places.setdefault(key, [r["location"].strip(), 0])[1] += 1
        if r.get("asset_tag"):
            assets.setdefault(r["asset_tag"], [f"{r['asset_tag']} ({r.get('asset_name') or ''})", 0])[1] += 1

    per_day = {}
    tz = local_tz()
    for r in rows:
        created = parse_ts(r["created_at"])
        if created:
            day = created.astimezone(tz).date()
            per_day[day] = per_day.get(day, 0) + 1
    days = []
    if start and end:
        first = max(start, end - timedelta(days=30))
        d = first
        while d <= end:
            days.append((d.strftime("%b %d").replace(" 0", " "), per_day.get(d, 0)))
            d += timedelta(days=1)

    return {
        "total": total, "by_status": by_status, "by_priority": by_priority,
        "by_category": sorted(cats.items(), key=lambda kv: -kv[1]),
        "overdue": sum(1 for r in rows if r.get("is_overdue")), "resolved": len(resolved),
        "avg_resolution": average([hours_between(r["created_at"], r["resolved_at"]) for r in resolved]),
        "avg_first_response": average([hours_between(r["created_at"], r["first_response_at"])
                                       for r in rows if r.get("first_response_at")]),
        "sla_pct": on_time(resolved, "resolved_at", "due_at"),
        "response_pct": on_time(rows, "first_response_at", "response_due_at"),
        "avg_rating": average(ratings), "rating_count": len(ratings),
        "unassigned": sum(1 for r in rows if r["status"] == "OPEN" and not r.get("assigned_staff_id")),
        "staff": sorted(
            ({"name": k, "assigned": v["assigned"], "resolved": v["resolved"],
              "avg_hours": average(v["hours"]), "avg_rating": average(v["ratings"])}
             for k, v in staff.items()), key=lambda x: -x["assigned"]),
        "top_places": [(v[0], v[1]) for v in sorted(places.values(), key=lambda x: -x[1])[:6]],
        "top_assets": [(v[0], v[1]) for v in sorted(assets.values(), key=lambda x: -x[1])[:6]],
        "per_day": days,
    }


def daily_counts(start, end):
    tz = local_tz()
    lo = datetime.combine(start, datetime.min.time(), tzinfo=tz)
    hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    counts = {start + timedelta(days=i): 0 for i in range((end-start).days + 1)}
    offset = 0
    while True:
        rows = (db().table("tickets").select("created_at").gte("created_at",lo.isoformat()).lt("created_at",hi.isoformat())
                .order("created_at").order("ticket_id").range(offset,offset+499).execute().data or [])
        for row in rows:
            day = parse_ts(row["created_at"]).astimezone(tz).date()
            counts[day] += 1
        if len(rows) < 500:
            return list(counts.items())
        offset += len(rows)

@bp.get("/reports/daily")
@role_required(ROLE_ADMIN)
def daily_report():
    today = datetime.now(local_tz()).date()
    first = today.replace(day=1)
    last = today.replace(day=monthrange(today.year,today.month)[1])
    try:
        start = datetime.strptime(request.args.get("daily_start",first.isoformat()),"%Y-%m-%d").date()
        end = datetime.strptime(request.args.get("daily_end",last.isoformat()),"%Y-%m-%d").date()
        if not 0 <= (end-start).days <= 365:
            raise ValueError
    except ValueError:
        flash("Choose an end date on or after the start, within 366 days.", "error")
        start, end = first, last
    return render_template("daily_report.html", days=daily_counts(start,end), start=start, end=end)

@bp.route("/reports")
@role_required(ROLE_ADMIN)
def reports():
    start, end, lo, hi = report_range()
    try:
        rows = load_report_rows(lo, hi)
    except Exception:
        current_app.logger.exception("Report failed")
        rows = []
        flash("Could not load the report data.", "error")
    first = datetime.now(local_tz()).date().replace(day=1)
    try:
        preview = daily_counts(first, first + timedelta(days=4))
    except Exception:
        current_app.logger.exception("Daily ticket preview failed")
        preview = []
        flash("Daily ticket counts could not be loaded.", "error")
    return render_template(
        "admin_reports.html", daily_preview=preview, r=compute_report(rows, start, end), start=start, end=end,
        recent=rows[:25], generated=fmt_dt(now_iso()), tz=tz_label(),
    )


@bp.route("/reports/export.csv")
@role_required(ROLE_ADMIN)
def reports_export():
    start, end, lo, hi = report_range()
    out = io.StringIO()
    out.write("\ufeff")
    writer = csv.writer(out)
    writer.writerow(["Ticket number", "Title", "Category", "Priority", "Status", "Location", "Equipment",
                     "Requester", "Requester type", "Assigned to", "Received via", "Submitted",
                     "Respond by", "First response", "Resolve by", "Resolved", "Closed", "Rating",
                     "Overdue", "Resolution notes"])
    for r in load_report_rows(lo, hi):
        writer.writerow([csv_safe(x) for x in (
            r["ticket_number"], r["title"], r["category_name"], r["priority"], r["status"],
            r.get("location"), r.get("asset_tag"), r["requester_name"], r.get("requester_type"),
            r.get("staff_name"), SOURCES.get(r.get("source"), r.get("source")),
            fmt_dt(r["created_at"]), fmt_dt(r.get("response_due_at")), fmt_dt(r.get("first_response_at")),
            fmt_dt(r.get("due_at")), fmt_dt(r.get("resolved_at")), fmt_dt(r.get("closed_at")),
            r.get("rating"), "Yes" if r.get("is_overdue") else "No", r.get("resolution_notes"),
        )])
    audit(actor(), "REPORT_EXPORTED", "report", f"{start}..{end}", format="csv")
    return Response(out.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f"attachment; filename=helpdesk-tickets-{start}_{end}.csv"})


def build_report_pdf(r, rows, start, end, generated):
    from xml.sax.saxutils import escape
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.graphics.shapes import Drawing, Rect, String
    from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    navy, grey, line = colors.HexColor("#0c2456"), colors.HexColor("#5b6785"), colors.HexColor("#dde3ef")
    base = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=base["BodyText"], fontName="Helvetica", fontSize=8.5, leading=11)
    small = ParagraphStyle("s", parent=body, fontSize=7.5, leading=9.5, textColor=grey)
    h1 = ParagraphStyle("h1", parent=base["Heading1"], fontName="Helvetica-Bold", fontSize=18, textColor=navy, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=11, textColor=navy, spaceBefore=10, spaceAfter=4)
    P = lambda text, style=body: Paragraph(escape(str(text if text is not None else "-")), style)

    def table(data, widths, header=True):
        t = Table(data, colWidths=widths, repeatRows=1 if header else 0)
        style = [("FONTNAME", (0, 0), (-1, -1), "Helvetica"), ("FONTSIZE", (0, 0), (-1, -1), 8),
                 ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, -1), 0.4, line),
                 ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
        if header:
            style += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2fa")),
                      ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("TEXTCOLOR", (0, 0), (-1, 0), navy)]
        t.setStyle(TableStyle(style))
        return t

    def bars(items, width=170 * mm):
        items = list(items) or [("No data", 0)]
        peak = max((n for _, n in items), default=1) or 1
        d = Drawing(width, 14 * len(items) + 2)
        for i, (label, n) in enumerate(items):
            y = 14 * (len(items) - 1 - i) + 2
            d.add(String(0, y + 2, str(label)[:26], fontName="Helvetica", fontSize=8))
            d.add(Rect(120, y, 4 + (width - 160) * n / peak, 9, fillColor=navy, strokeColor=None))
            d.add(String(128 + (width - 160) * n / peak, y + 2, str(n), fontName="Helvetica-Bold", fontSize=8))
        return d

    story = []
    logo = os.path.join(current_app.root_path, "static", "img", "mpc-logo.png")
    head = [[Image(logo, 16 * mm, 16 * mm) if os.path.exists(logo) else "",
             [Paragraph("HelpDesk+ Ticket Report", h1),
              P(f"Marikina Polytechnic College  |  {start} to {end}  |  Generated {generated}", small)]]]
    ht = Table(head, colWidths=[20 * mm, 150 * mm])
    ht.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story += [ht, Spacer(1, 6)]

    kpi = [
        ("Tickets submitted", r["total"]), ("Resolved or closed", r["resolved"]),
        ("Avg. time to resolve", fmt_hours(r["avg_resolution"])),
        ("Resolved within target", f"{r['sla_pct']}%" if r["sla_pct"] is not None else "-"),
        ("Avg. first response", fmt_hours(r["avg_first_response"])),
        ("Answered within target", f"{r['response_pct']}%" if r["response_pct"] is not None else "-"),
        ("Overdue now", r["overdue"]),
        ("Satisfaction", f"{r['avg_rating']:.1f} / 5 ({r['rating_count']})" if r["avg_rating"] else "-"),
    ]
    cells = [[Paragraph(f"<b><font size=13 color='#0c2456'>{escape(str(v))}</font></b><br/><font size=7.5 color='#5b6785'>{escape(k)}</font>", body)
              for k, v in kpi[i:i + 4]] for i in (0, 4)]
    kt = Table(cells, colWidths=[42.5 * mm] * 4)
    kt.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, line), ("INNERGRID", (0, 0), (-1, -1), 0.5, line),
                            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [kt]

    story += [Paragraph("Tickets by status", h2), bars([(STATUS_LABELS[k], v) for k, v in r["by_status"].items()])]
    story += [Paragraph("Tickets by priority", h2), bars([(PRIORITIES[k], v) for k, v in r["by_priority"].items()])]
    story += [Paragraph("Tickets by category", h2), bars(r["by_category"][:8])]
    if r["per_day"]:
        story += [Paragraph("Tickets per day", h2), bars([(d, n) for d, n in r["per_day"] if n][:20])]

    if r["staff"]:
        data = [["Technician", "Assigned", "Resolved", "Avg. time", "Rating"]] + [
            [P(s["name"]), s["assigned"], s["resolved"], fmt_hours(s["avg_hours"]),
             f"{s['avg_rating']:.1f}" if s["avg_rating"] else "-"] for s in r["staff"]]
        story += [Paragraph("Technician workload", h2), table(data, [70 * mm, 25 * mm, 25 * mm, 25 * mm, 25 * mm])]
    if r["top_places"] or r["top_assets"]:
        story += [Paragraph("Problem hot spots", h2)]
        if r["top_places"]:
            story += [table([["Location", "Tickets"]] + [[P(a), b] for a, b in r["top_places"]], [130 * mm, 40 * mm])]
        if r["top_assets"]:
            story += [Spacer(1, 4), table([["Equipment reported most", "Tickets"]] + [[P(a), b] for a, b in r["top_assets"]], [130 * mm, 40 * mm])]

    if rows:
        data = [["Ticket", "Category", "Priority", "Status", "Assigned to", "Submitted"]]
        for t in rows[:40]:
            data.append([[P(t["ticket_number"]), P(t["title"][:60], small)], P(t["category_name"]),
                         PRIORITIES.get(t["priority"], t["priority"]), STATUS_LABELS.get(t["status"], t["status"]),
                         P(t.get("staff_name") or "-"), fmt_day(t["created_at"])])
        story += [Paragraph("Latest tickets in this period", h2),
                  table(data, [48 * mm, 28 * mm, 18 * mm, 22 * mm, 30 * mm, 24 * mm]),
                  P("Showing up to 40 tickets. Download the CSV for every ticket.", small)]

    def footer(canvas_, doc_):
        canvas_.saveState()
        canvas_.setFont("Helvetica", 7.5)
        canvas_.setFillColor(grey)
        canvas_.drawString(20 * mm, 10 * mm, "HelpDesk+  |  Marikina Polytechnic College")
        canvas_.drawRightString(A4[0] - 20 * mm, 10 * mm, f"Page {doc_.page}")
        canvas_.restoreState()

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=16 * mm,
                      bottomMargin=18 * mm, title="HelpDesk+ Ticket Report", author="HelpDesk+").build(
        story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


@bp.route("/reports/report.pdf")
@role_required(ROLE_ADMIN)
def reports_pdf():
    """A real PDF file you can save without printing."""
    start, end, lo, hi = report_range()
    rows = load_report_rows(lo, hi)
    pdf = build_report_pdf(compute_report(rows, start, end), rows, start, end, fmt_dt(now_iso()))
    audit(actor(), "REPORT_EXPORTED", "report", f"{start}..{end}", format="pdf")
    return Response(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f"attachment; filename=helpdesk-report-{start}_{end}.pdf"})


# ------------------------------------------------------------------ #
#  System settings                                                   #
# ------------------------------------------------------------------ #
PRIORITY_KEYS = ("urgent", "high", "normal", "low")


def email_status():
    return {
        "configured": mailer.is_configured(),
        "host": mailer.backend_label(),
        "sender": mask_email(mailer.sender_address()) if mailer.sender_address() else "",
        "base_url": os.getenv("APP_BASE_URL", "").strip(),
        "last_error": mailer.last_error(),
    }


@bp.route("/settings", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def settings():
    errors = {}
    current = get_settings()
    values = dict(current)

    if request.method == "POST":
        f = request.form
        onoff = lambda key: "true" if f.get(key) == "on" else "false"
        new = {
            "registration_open": onoff("registration_open"),
            "email_ticket_updates": onoff("email_ticket_updates"),
            "email_account_updates": onoff("email_account_updates"),
            "auto_assign": onoff("auto_assign"),
            "support_contact": cap_first(f.get("support_contact", "")),
            "timezone": f.get("timezone", ""),
            "outage_threshold": f.get("outage_threshold", "").strip(),
        }
        for pr in PRIORITY_KEYS:
            for prefix in ("sla", "response"):
                key = f"{prefix}_hours_{pr}"
                raw = f.get(key, "").strip()
                if not raw.isdigit() or not 1 <= int(raw) <= 720:
                    errors[key] = "Enter whole hours from 1 to 720."
                new[key] = raw
            if (not errors.get(f"sla_hours_{pr}") and not errors.get(f"response_hours_{pr}")
                    and int(new[f"response_hours_{pr}"]) > int(new[f"sla_hours_{pr}"])):
                errors[f"response_hours_{pr}"] = "Must not be longer than the resolve time."
        if not new["outage_threshold"].isdigit() or not 2 <= int(new["outage_threshold"]) <= 50:
            errors["outage_threshold"] = "Enter a number from 2 to 50."
        if new["timezone"] not in TIMEZONES:
            errors["timezone"] = "Choose a time zone from the list."
        if len(new["support_contact"]) > 120:
            errors["support_contact"] = "Please keep it under 120 characters."
        values = new

        if not errors:
            try:
                save_settings(new, actor())
                audit(actor(), "SETTINGS_UPDATED", "settings", None,
                      **{k: v for k, v in new.items() if current.get(k) != v})
                flash("Settings saved. New targets apply to tickets submitted from now on.", "success")
                return redirect(url_for("admin.settings"))
            except Exception:
                current_app.logger.exception("Saving settings failed")
                errors["form"] = "Could not save the settings."

    return render_template("admin_settings.html", errors=errors, values=values,
                           email=email_status(), timezones=TIMEZONES, keys=PRIORITY_KEYS)


@bp.route("/settings/test-email", methods=["POST"])
@role_required(ROLE_ADMIN)
@guarded
def test_email():
    me = g.profile
    result = mailer.send_notice(
        me["email"], "HelpDesk+ test email", "Your email is working", me.get("full_name") or "there",
        "This is a test message from HelpDesk+. If you can read it, ticket updates and password emails will be delivered.",
        safe_app_url("dashboard"), allow_console=current_app.debug)
    if result == "sent":
        flash(f"Test email sent to {mask_email(me['email'])}. Check the inbox (and spam).", "success")
    elif result == "console":
        flash("Email sending is not set up, so the test message was printed in the terminal instead.", "info")
    else:
        flash("The test email could not be sent. " + (mailer.last_error() or
              "Check SMTP_HOST, SMTP_USER and SMTP_PASSWORD in .env.") +
              " After changing .env, stop and start the program again.", "error")
    return redirect(url_for("admin.settings"))


# ------------------------------------------------------------------ #
#  Announcements (campus-wide notices)                               #
# ------------------------------------------------------------------ #
@bp.route("/announcements", methods=["GET", "POST"])
@role_required(ROLE_ADMIN, ROLE_STAFF)
def announcements():
    errors, values = {}, {"severity": "INFO"}
    if request.method == "POST":
        f = request.form
        title = cap_first(f.get("title", ""))
        message = cap_first_ml(f.get("message", ""))
        severity = f.get("severity", "")
        until = f.get("until", "").strip()
        values = {"title": title, "message": message, "severity": severity, "until": until}
        check_text(errors, "title", title, "title", 3, 120)
        check_text(errors, "message", message, "message", 3, 1000)
        if severity not in ("INFO", "WARNING", "OUTAGE"):
            errors["severity"] = "Choose a type."
        ends_at = None
        if until:
            try:
                d = datetime.strptime(until, "%Y-%m-%d")
                ends_at = datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=local_tz())
                if ends_at < datetime.now(local_tz()):
                    errors["until"] = "Choose today or a later date."
            except ValueError:
                errors["until"] = "Enter a valid date."
        if not errors:
            try:
                db().table("announcements").insert({
                    "title": title, "message": message, "severity": severity,
                    "ends_at": ends_at.isoformat() if ends_at else None, "created_by": actor(),
                }).execute()
                clear_banner_cache()
                audit(actor(), "ANNOUNCEMENT_POSTED", "announcement", None, title=title)
                flash("Announcement posted. Everyone will see it at the top of their pages.", "success")
                return redirect(url_for("admin.announcements"))
            except Exception:
                current_app.logger.exception("Announcement failed")
                errors["form"] = "Could not post the announcement."
    rows = db().table("announcements").select("*").order("created_at", desc=True).limit(50).execute().data or []
    if rows:
        ids = [a["announcement_id"] for a in rows]
        votes = db().table("announcement_votes").select("announcement_id,helpful").in_("announcement_id", ids)
        totals = {key: [0, 0] for key in ids}
        offset = 0
        while True:
            page = votes.order("announcement_id").order("user_id").range(offset, offset + 499).execute().data or []
            for vote in page:
                totals[vote["announcement_id"]][int(vote["helpful"])] += 1
            if len(page) < 500:
                break
            offset += len(page)
        for a in rows:
            a["unhelpful_count"], a["helpful_count"] = totals[a["announcement_id"]]
    return render_template("admin_announcements.html", rows=rows, errors=errors, values=values)


@bp.route("/announcements/<int:announcement_id>/toggle", methods=["POST"])
@role_required(ROLE_ADMIN)
@guarded
def announcement_toggle(announcement_id):
    rows = db().table("announcements").select("is_active").eq("announcement_id", announcement_id).limit(1).execute().data or []
    if rows:
        db().table("announcements").update({"is_active": not rows[0]["is_active"]}) \
            .eq("announcement_id", announcement_id).execute()
        clear_banner_cache()
    return redirect(url_for("admin.announcements"))


@bp.route("/announcements/<int:announcement_id>/delete", methods=["POST"])
@role_required(ROLE_ADMIN)
@guarded
def announcement_delete(announcement_id):
    db().table("announcements").delete().eq("announcement_id", announcement_id).execute()
    clear_banner_cache()
    flash("Announcement deleted.", "success")
    return redirect(url_for("admin.announcements"))


# ------------------------------------------------------------------ #
#  System health: what is set up, what is missing                    #
# ------------------------------------------------------------------ #
HEALTH_CHECKS = [
    ("users", "user_id, role, status, user_type, id_number, department, year_level, first_name, is_available, consent_at, deleted_at, last_seen_at"),
    ("categories", "category_id, category_name, is_active"),
    ("tickets", "ticket_id, due_at, response_due_at, first_response_at, asset_id, source, created_by, rating, resolution_notes, after_hours"),
    ("ticket_details", "ticket_id, is_overdue, is_response_late, asset_tag, created_by_name, queue_rank, after_hours"),
    ("ticket_history", "history_id, action, updated_by"),
    ("ticket_comments", "comment_id, is_internal"),
    ("notifications", "notification_id, read_at"),
    ("audit_logs", "log_id, details"),
    ("system_settings", "setting_key, setting_value"),
    ("assets", "asset_id, asset_tag, status"),
    ("staff_skills", "staff_id, category_id"),
    ("kb_articles", "article_id, is_published, helpful_yes"),
    ("kb_votes", "article_id, user_id"),
    ("announcements", "announcement_id, severity, is_active"),
    ("office_closures", "closure_date, reason"),
    ("password_history", "id, changed_via"),
    ("password_reset_tokens", "id, purpose, used_at"),
]


@bp.route("/health/write-test", methods=["POST"])
@role_required(ROLE_ADMIN)
def health_write_test():
    """Really saves a conversation message and deletes it again, to prove that saving works.
    If it fails, the exact database reason is shown."""
    try:
        rows = db().table("tickets").select("ticket_id").limit(1).execute().data or []
        if not rows:
            flash("There are no tickets yet, so the message test cannot run. Submit one ticket, then try again.", "info")
            return redirect(url_for("admin.health"))
        saved = db().table("ticket_comments").insert({
            "ticket_id": rows[0]["ticket_id"], "author_id": actor(),
            "body": "System health test (removed right away)", "is_internal": True,
        }).execute().data[0]
        db().table("ticket_comments").delete().eq("comment_id", saved["comment_id"]).execute()
        flash("Saving messages works: a test message was saved and removed again.", "success")
    except Exception as exc:
        current_app.logger.exception("Health write test failed")
        flash(f"Saving a message FAILED. The database says: {str(exc)[:400]}", "error")
    return redirect(url_for("admin.health"))


def tail_log(lines=60):
    """The latest lines of logs/helpdesk.log, so errors can be read right in the browser."""
    path = os.path.join(current_app.root_path, "logs", "helpdesk.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            rows = handle.readlines()[-400:]
    except OSError:
        return []
    return [r.rstrip()[:300] for r in rows if r.strip()][-lines:]


@bp.route("/health")
@role_required(ROLE_ADMIN)
def health():
    results = []
    for table, cols in HEALTH_CHECKS:
        try:
            db().table(table).select(cols).limit(1).execute()
            results.append({"name": table, "ok": True, "detail": ""})
        except Exception as exc:
            text = str(exc).replace("\n", " ")
            results.append({"name": table, "ok": False, "detail": text[:220]})
    mail = email_status()
    config = [
        {"name": "Database service key", "ok": admin_available(), "detail": "SUPABASE_SERVICE_KEY is set." if admin_available() else "Add SUPABASE_SERVICE_KEY to .env."},
        {"name": "Email sending (SMTP)", "ok": mail["configured"], "detail": (f"{mail['host']} as {mail['sender']}" + (f". Last problem: {mailer.last_error()}" if mailer.last_error() else "")) if mail["configured"] else "Not set up. Emails only print in the terminal. Set BREVO_API_KEY and MAIL_FROM (recommended), or the SMTP_ settings."},
        {"name": "Website address for email links", "ok": bool(mail["base_url"]), "detail": mail["base_url"] or "APP_BASE_URL is empty. Fine for testing on your computer; set it before going live."},
        {"name": "Secure session cookie", "ok": bool(current_app.config.get("SESSION_COOKIE_SECURE")), "detail": "On." if current_app.config.get("SESSION_COOKIE_SECURE") else "Off. Turn on SESSION_COOKIE_SECURE=true once the site uses https://."},
        {"name": "Debug mode", "ok": not current_app.debug, "detail": "Off." if not current_app.debug else "ON. Turn it off (app.run(debug=False)) before real users use the system."},
    ]
    return render_template("admin_health.html", results=results, config=config,
                           failed=sum(1 for r in results if not r["ok"]), errors=tail_log())


# ------------------------------------------------------------------ #
#  Activity log                                                      #
# ------------------------------------------------------------------ #
@bp.route("/audit")
@role_required(ROLE_ADMIN)
def audit_log():
    action = re.sub(r"[^A-Za-z0-9_ ]", "", request.args.get("action", ""))[:80].strip()
    day = request.args.get("date", "").strip()
    page = max(1, request.args.get("page", 1, type=int))
    query = db().table("audit_logs").select("*", count="exact")
    if action:
        query = query.ilike("action", "%" + action.upper().replace(" ", "_") + "%")
    if day:
        try:
            start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=local_tz())
            query = query.gte("created_at", start.isoformat()).lt("created_at", (start + timedelta(days=1)).isoformat())
        except ValueError:
            flash("Choose a valid activity date.", "error")
            day = ""
    offset = (page - 1) * PAGE_SIZE
    result = query.order("created_at", desc=True).order("log_id", desc=True).range(offset, offset + PAGE_SIZE - 1).execute()
    rows = result.data or []
    people = names_for([r["actor_id"] for r in rows])
    return render_template("admin_audit.html", rows=rows, people=people, action=action, day=day,
                           page=page, pages=max(1, ((result.count or 0)+PAGE_SIZE-1)//PAGE_SIZE))

@bp.post("/announcements/<int:announcement_id>/vote")
@role_required(ROLE_REQUESTER)
def announcement_vote(announcement_id):
    answer = request.form.get("helpful")
    if answer not in ("yes", "no") or not any(a["announcement_id"] == announcement_id for a in active_announcements()):
        abort(400)
    db().table("announcement_votes").upsert(
        {"announcement_id":announcement_id, "user_id":actor(), "helpful":answer == "yes"},
        on_conflict="announcement_id,user_id").execute()
    flash("Your feedback was saved.", "success")
    return redirect(safe_next(request.form.get("next"), url_for("dashboard")))

"""Administrator pages: users, categories, reports, settings, activity log."""
import csv
import io
import re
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
    status = request.args.get("status", "ALL").upper()
    q = re.sub(r"[^\w .@-]", "", request.args.get("q", "")).strip()

    try:
        everyone = fetch_users()
    except Exception:
        current_app.logger.exception("User list failed")
        everyone = []
        flash("Could not load the user list.", "error")

    counts = {"ALL": len(everyone)}
    for s in (STATUS_PENDING, STATUS_ACTIVE, STATUS_REJECTED, STATUS_DISABLED):
        counts[s] = sum(1 for u in everyone if status_of(u) == s)

    rows = everyone
    if status in counts and status != "ALL":
        rows = [u for u in rows if status_of(u) == status]
    if q:
        needle = q.lower()
        rows = [
            u for u in rows
            if needle in (u.get("full_name") or "").lower()
            or needle in (u.get("username") or "").lower()
            or needle in (u.get("email") or "").lower()
            or needle in (u.get("id_number") or "").lower()
        ]
    return render_template("admin_users.html", users=rows, counts=counts, status=status, q=q)


@bp.route("/users/export.csv")
@role_required(ROLE_ADMIN)
def users_export():
    out = io.StringIO()
    out.write("\ufeff")  # lets Excel read accents correctly
    writer = csv.writer(out)
    writer.writerow(["Full name", "Username", "Email", "Role", "Type", "ID number",
                     "Department / Program", "Year level", "Phone", "Status", "Registered"])
    for u in fetch_users():
        writer.writerow([csv_safe(x) for x in (
            u.get("full_name"), u.get("username"), u.get("email"), role_of(u),
            role_label(u), u.get("id_number"), u.get("department"), u.get("year_level"),
            u.get("phone"), status_of(u), fmt_dt(u.get("created_at")),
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
            person = load_profile(user_id)
            updates = {"status": new_status}
            if new_status == STATUS_ACTIVE and person and status_of(person) in (
                    STATUS_PENDING, STATUS_REJECTED):
                updates.update(approved_by=actor(), approved_at=now_iso())
            db().table("users").update(updates).eq("user_id", user_id).execute()
            audit(actor(), f"USER_{new_status}", "user", user_id,
                  user=(person or {}).get("username"))

            if person and new_status == STATUS_ACTIVE:
                email_event(person, "Your HelpDesk+ account was approved",
                            "Your account is approved",
                            "Good news! An administrator approved your account. "
                            "You can now log in and submit IT tickets.", "login")
            elif person and new_status == STATUS_REJECTED:
                email_event(person, "Your HelpDesk+ registration",
                            "Registration not approved",
                            "Your registration was not approved. Please visit the "
                            "IT office if you think this is a mistake.")
            flash({
                STATUS_ACTIVE: "Account approved. The user was emailed and can now log in.",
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
    person = load_profile(user_id)
    if not person:
        abort(404)
    is_self = user_id == session.get("user_id")
    is_student = bool(person.get("year_level")) or (person.get("user_type") or "") == "STUDENT"
    errors = {}

    from account import split_full_name
    first, mi, last = (person.get("first_name"), person.get("middle_initial"), person.get("surname"))
    if not (first and last):
        first, mi, last = split_full_name(person.get("full_name"))
    year_key = next((k for k, v in YEAR_LEVELS.items() if v == person.get("year_level")), "")
    values = {
        "first_name": first, "middle_initial": mi or "", "surname": last, "no_middle": not mi,
        "phone": person.get("phone") or "", "id_number": person.get("id_number") or "",
        "department": person.get("department") or "", "year_level": year_key,
        "role": role_of(person),
    }

    if request.method == "POST":
        f = request.form
        values, full_name = parse_name(f, errors)
        phone_raw = f.get("phone", "")
        phone, phone_err = normalize_phone(phone_raw)
        if phone_err:
            errors["phone"] = phone_err
        id_number = f.get("id_number", "").strip().upper()
        department = title_phrase(f.get("department", ""))
        year = f.get("year_level", "")
        role = role_of(person) if is_self else f.get("role", "").upper()
        values.update(phone=phone_raw, id_number=id_number, department=department,
                      year_level=year, role=role)

        if role not in (ROLE_REQUESTER, ROLE_STAFF, ROLE_ADMIN):
            errors["role"] = "Choose a role."
        if id_number and not ID_RE.match(id_number):
            errors["id_number"] = "3-20 characters: letters, numbers and hyphens only."
        if department and not DEPT_RE.match(department):
            errors["department"] = "Use letters, numbers and basic punctuation (2-80 characters)."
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
                    "middle_initial": values["middle_initial"] or None,
                    "surname": values["surname"], "phone": phone,
                    "id_number": id_number or None, "department": department or None,
                    "role": role,
                }
                if is_student and year:
                    updates["year_level"] = YEAR_LEVELS[year]
                if role == ROLE_STAFF:
                    updates["user_type"] = "IT_STAFF"
                elif role_of(person) == ROLE_STAFF and (person.get("user_type") == "IT_STAFF"):
                    updates["user_type"] = "STAFF"
                db().table("users").update(updates).eq("user_id", user_id).execute()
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
    )


@bp.route("/users/<user_id>/send-reset", methods=["POST"])
@role_required(ROLE_ADMIN)
def user_send_reset(user_id):
    person = load_profile(user_id)
    if not person:
        abort(404)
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
#  Create an IT Staff account                                        #
# ------------------------------------------------------------------ #
@bp.route("/staff/new", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def staff_new():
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
                current_app.logger.exception("Duplicate check failed")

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
                    {"role": ROLE_STAFF, "status": STATUS_ACTIVE, "user_type": "IT_STAFF",
                     "first_name": values["first_name"],
                     "middle_initial": values["middle_initial"] or None,
                     "surname": values["surname"],
                     "approved_by": actor(), "approved_at": now_iso()},
                    base={"full_name": full_name, "username": username, "email": email},
                )
                record_password(uid, password, "admin_created")
                audit(actor(), "STAFF_CREATED", "user", uid, user=username)
                flash(f"IT Staff account created for {full_name}. They can log in now "
                      f"with username \"{username}\" and the temporary password you set.",
                      "success")
                return redirect(url_for("admin.users"))
            except Exception:
                current_app.logger.exception("Staff creation failed")
                if uid:
                    try:
                        get_admin_client().auth.admin.delete_user(uid)
                    except Exception:
                        current_app.logger.exception("Rollback failed")
                errors["form"] = ("Could not create the account. Check that the email "
                                  "is new and that the database setup (schema.sql) was run.")

    return render_template("admin_staff_new.html", errors=errors, values=values)


# ------------------------------------------------------------------ #
#  Manage categories                                                 #
# ------------------------------------------------------------------ #
@bp.route("/categories", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def categories():
    errors, values = {}, {}
    rows = list_categories(active_only=False)

    if request.method == "POST":
        name = cap_first(request.form.get("category_name", ""))
        desc = cap_first(request.form.get("description", ""))
        values = {"category_name": name, "description": desc}
        check_text(errors, "category_name", name, "category name", 2, 60)
        if len(desc) > 200:
            errors["description"] = "Please keep it under 200 characters."
        if not errors and any(c["category_name"].lower() == name.lower() for c in rows):
            errors["category_name"] = "That category already exists."
        if not errors:
            try:
                db().table("categories").insert(
                    {"category_name": name, "description": desc or None}).execute()
                audit(actor(), "CATEGORY_CREATED", "category", name)
                flash(f"Category \"{name}\" added.", "success")
                return redirect(url_for("admin.categories"))
            except Exception:
                current_app.logger.exception("Category creation failed")
                errors["form"] = "Could not add the category."
    return render_template("admin_categories.html", rows=rows, errors=errors, values=values)


@bp.route("/categories/<int:category_id>", methods=["POST"])
@role_required(ROLE_ADMIN)
def category_update(category_id):
    name = cap_first(request.form.get("category_name", ""))
    desc = cap_first(request.form.get("description", ""))
    active = request.form.get("is_active") == "on"
    rows = list_categories(active_only=False)
    errors = {}
    check_text(errors, "n", name, "category name", 2, 60)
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
            audit(actor(), "CATEGORY_UPDATED", "category", category_id,
                  name=name, active=active)
            flash("Category saved.", "success")
        except Exception:
            current_app.logger.exception("Category update failed")
            flash("Could not save the category.", "error")
    return redirect(url_for("admin.categories"))


# ------------------------------------------------------------------ #
#  Reports (view, print, download)                                   #
# ------------------------------------------------------------------ #
REPORT_COLS = (
    "ticket_number, title, status, priority, category_name, location, requester_name, "
    "requester_type, staff_name, assigned_staff_id, created_at, due_at, first_response_at, "
    "resolved_at, closed_at, rating, is_overdue, resolution_notes"
)


def report_range():
    today = datetime.now(PH_TZ).date()
    def read(name, fallback):
        raw = request.args.get(name, "")
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            return fallback
    end = read("to", today)
    start = read("from", end - timedelta(days=29))
    if start > end:
        start, end = end, start
    if (end - start).days > 366:
        start = end - timedelta(days=366)
    # tickets created from 00:00 (PHT) of `start` until the end of `end`
    lo = datetime(start.year, start.month, start.day, tzinfo=PH_TZ)
    hi = datetime(end.year, end.month, end.day, tzinfo=PH_TZ) + timedelta(days=1)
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


def compute_report(rows):
    total = len(rows)
    by_status = {s: sum(1 for r in rows if r["status"] == s) for s in TICKET_STATUSES}
    by_priority = {p: sum(1 for r in rows if r["priority"] == p) for p in PRIORITIES}
    cats = {}
    for r in rows:
        cats[r["category_name"]] = cats.get(r["category_name"], 0) + 1
    by_category = sorted(cats.items(), key=lambda kv: -kv[1])

    resolved = [r for r in rows if r.get("resolved_at")]
    with_due = [r for r in resolved if r.get("due_at")]
    met = [r for r in with_due
           if (parse_ts(r["resolved_at"]) and parse_ts(r["due_at"])
               and parse_ts(r["resolved_at"]) <= parse_ts(r["due_at"]))]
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
    staff_rows = sorted(
        ({"name": k, "assigned": v["assigned"], "resolved": v["resolved"],
          "avg_hours": average(v["hours"]), "avg_rating": average(v["ratings"])}
         for k, v in staff.items()),
        key=lambda x: -x["assigned"],
    )

    return {
        "total": total, "by_status": by_status, "by_priority": by_priority,
        "by_category": by_category, "overdue": sum(1 for r in rows if r.get("is_overdue")),
        "resolved": len(resolved),
        "avg_resolution": average([hours_between(r["created_at"], r["resolved_at"]) for r in resolved]),
        "avg_first_response": average([hours_between(r["created_at"], r["first_response_at"])
                                       for r in rows if r.get("first_response_at")]),
        "sla_pct": round(100 * len(met) / len(with_due)) if with_due else None,
        "avg_rating": average(ratings), "rating_count": len(ratings),
        "unassigned": sum(1 for r in rows if r["status"] == "OPEN" and not r.get("assigned_staff_id")),
        "staff": staff_rows,
    }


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
    return render_template(
        "admin_reports.html", r=compute_report(rows), start=start, end=end,
        recent=rows[:25], generated=fmt_dt(now_iso()),
    )


@bp.route("/reports/export.csv")
@role_required(ROLE_ADMIN)
def reports_export():
    start, end, lo, hi = report_range()
    out = io.StringIO()
    out.write("\ufeff")
    writer = csv.writer(out)
    writer.writerow(["Ticket number", "Title", "Category", "Priority", "Status", "Location",
                     "Requester", "Requester type", "Assigned to", "Submitted", "Due",
                     "First response", "Resolved", "Closed", "Rating", "Overdue",
                     "Resolution notes"])
    for r in load_report_rows(lo, hi):
        writer.writerow([csv_safe(x) for x in (
            r["ticket_number"], r["title"], r["category_name"], r["priority"], r["status"],
            r.get("location"), r["requester_name"], r.get("requester_type"), r.get("staff_name"),
            fmt_dt(r["created_at"]), fmt_dt(r.get("due_at")), fmt_dt(r.get("first_response_at")),
            fmt_dt(r.get("resolved_at")), fmt_dt(r.get("closed_at")), r.get("rating"),
            "Yes" if r.get("is_overdue") else "No", r.get("resolution_notes"),
        )])
    audit(actor(), "REPORT_EXPORTED", "report", f"{start}..{end}")
    return Response(out.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f"attachment; filename=helpdesk-tickets-{start}_{end}.csv"})


# ------------------------------------------------------------------ #
#  System settings                                                   #
# ------------------------------------------------------------------ #
@bp.route("/settings", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def settings():
    errors = {}
    current = get_settings()
    values = dict(current)

    if request.method == "POST":
        f = request.form
        new = {
            "registration_open": "true" if f.get("registration_open") == "on" else "false",
            "email_notifications": "true" if f.get("email_notifications") == "on" else "false",
            "support_contact": cap_first(f.get("support_contact", "")),
        }
        for pr in ("urgent", "high", "normal", "low"):
            key = f"sla_hours_{pr}"
            raw = f.get(key, "").strip()
            if not raw.isdigit() or not 1 <= int(raw) <= 720:
                errors[key] = "Enter whole hours from 1 to 720."
            new[key] = raw
        if len(new["support_contact"]) > 120:
            errors["support_contact"] = "Please keep it under 120 characters."
        values = new

        if not errors:
            try:
                save_settings(new, actor())
                audit(actor(), "SETTINGS_UPDATED", "settings", None,
                      **{k: v for k, v in new.items() if current.get(k) != v})
                flash("Settings saved. New SLA hours apply to tickets submitted from now on.", "success")
                return redirect(url_for("admin.settings"))
            except Exception:
                current_app.logger.exception("Saving settings failed")
                errors["form"] = "Could not save the settings."

    return render_template("admin_settings.html", errors=errors, values=values)


# ------------------------------------------------------------------ #
#  Activity log                                                      #
# ------------------------------------------------------------------ #
@bp.route("/audit")
@role_required(ROLE_ADMIN)
def audit_log():
    rows = (
        db().table("audit_logs").select("*")
        .order("created_at", desc=True).limit(150).execute()
    ).data or []
    people = names_for([r["actor_id"] for r in rows])
    return render_template("admin_audit.html", rows=rows, people=people)

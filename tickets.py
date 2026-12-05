"""Tickets: submit, list, queue, smart assignment, update, comment, close, reopen."""
import io
import uuid
from PIL import Image, ImageOps, UnidentifiedImageError
from flask import send_file
from datetime import datetime, timedelta, timezone

from flask import (
    Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template,
    request, session, url_for,
)

from campus_locations import location_text
from core import *  # noqa: F401,F403

bp = Blueprint("tickets", __name__)

LIST_COLS = (
    "ticket_id, ticket_number, title, status, priority, created_at, due_at, "
    "is_overdue, is_response_late, category_name, requester_name, staff_name, "
    "assigned_staff_id, asset_tag"
)
ACTION_LABELS = {
    "CREATED": "Ticket submitted", "ACCEPTED": "Accepted by technician",
    "ASSIGNED": "Assigned", "STATUS_CHANGE": "Status changed",
    "PRIORITY_CHANGE": "Priority changed", "NOTE": "Progress note",
    "REOPENED": "Re-opened by requester", "CLOSED": "Closed",
}

# One-tap suggested replies (they fill the message box; the person can still edit them).
QUICK_REPLIES = {
    ROLE_REQUESTER: [
        "Thank you! I will wait for your update.",
        "The problem is still happening.",
        "I tried that, but it did not help.",
        "It is working now. Thank you!",
        "I am at the location now. You can come by.",
        "Please come by in the afternoon.",
    ],
    ROLE_STAFF: [
        "Got it. I am working on this now.",
        "I am on my way to your location.",
        "Could you share more details, like the exact error message?",
        "Please restart the device and tell me if it helps.",
        "I need a bit more time. I will update you soon.",
        "Is the device available for me to check today?",
        "Fixed. Please test it and confirm.",
    ],
    ROLE_ADMIN: [
        "Thanks for reporting. We are looking into it.",
        "Assigned. Please prioritize this.",
        "Please update the status when you have news.",
        "This is a known issue. We will post an update soon.",
    ],
}
QUICK_NOTES = [
    "Restarted the device and it is working normally.",
    "Replaced the faulty part and tested it.",
    "Reinstalled the software and tested it.",
    "Reset the password and informed the user.",
    "Waiting for the requester to give more details.",
    "Needs a replacement part. Requested from the supplier.",
]


# ------------------------------------------------------------------ #
#  Helpers                                                           #
# ------------------------------------------------------------------ #
def db():
    return get_admin_client()


def clean_multiline(raw):
    lines = [ln.rstrip() for ln in (raw or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    text = "\n".join(lines).strip()
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text


def fix_text(raw):
    """Tidy a free-text field and start it with a capital letter."""
    return cap_first_ml(clean_multiline(raw))


def load_ticket(ticket_id):
    rows = (
        db().table("ticket_details").select("*")
        .eq("ticket_id", ticket_id).limit(1).execute()
    ).data or []
    return rows[0] if rows else None


def require_ticket(ticket_id):
    """Fetch a ticket the current user is allowed to see (else 404)."""
    ticket = load_ticket(ticket_id)
    if not ticket:
        abort(404)
    if role_of(g.profile) == ROLE_REQUESTER and ticket["requester_id"] != g.profile["user_id"]:
        abort(404)  # do not reveal that the ticket exists
    return ticket


def allowed_statuses(role, ticket, uid):
    """Statuses the current user may move this ticket to."""
    status, assigned = ticket["status"], ticket["assigned_staff_id"]
    if role != ROLE_ADMIN and not (role == ROLE_STAFF and assigned == uid):
        return []
    if status == "ON HOLD":
        before_hold = stage_before_hold(ticket)
        if before_hold == "IN PROGRESS":
            return ["IN PROGRESS", "RESOLVED"]
        return ["IN PROGRESS"] if before_hold == "OPEN" and assigned else [before_hold]
    if not assigned:
        return []
    return {
        "ASSIGNED": ["OPEN"],
        "OPEN": ["IN PROGRESS", "ON HOLD"],
        "IN PROGRESS": ["RESOLVED", "ON HOLD"],
        "RESOLVED": ["CLOSED"],
    }.get(status, [])


def stage_before_hold(ticket):
    if not ticket.get("assigned_staff_id"):
        return "OPEN"
    rows = (db().table("ticket_history").select("previous_status")
            .eq("ticket_id", ticket["ticket_id"]).eq("action", "STATUS_CHANGE")
            .eq("new_status", "ON HOLD").order("history_id", desc=True).limit(1).execute().data)
    previous = rows[0]["previous_status"] if rows else None
    return previous if previous in ("OPEN", "IN PROGRESS") else "ASSIGNED"


def update_current_ticket(ticket, changes):
    query = (db().table("tickets").update(changes).eq("ticket_id", ticket["ticket_id"])
             .eq("status", ticket["status"]))
    assigned = ticket.get("assigned_staff_id")
    query = query.eq("assigned_staff_id", assigned) if assigned else query.is_("assigned_staff_id", "null")
    return bool(query.execute().data)


def first_response(ticket, updates):
    if not ticket.get("first_response_at"):
        updates["first_response_at"] = now_iso()


def hold_extension(ticket):
    """When work resumes after ON HOLD, the target time moves by the time spent waiting."""
    if not ticket.get("due_at"):
        return None
    last = (
        db().table("ticket_history").select("updated_at")
        .eq("ticket_id", ticket["ticket_id"]).eq("action", "STATUS_CHANGE").eq("new_status", "ON HOLD")
        .order("updated_at", desc=True).limit(1).execute()
    ).data or []
    started, due = (parse_ts(last[0]["updated_at"]) if last else None), parse_ts(ticket["due_at"])
    if not started or not due:
        return None
    return (due + (datetime.now(timezone.utc) - started)).isoformat()


def back(ticket_id):
    return redirect(url_for("tickets.detail", ticket_id=ticket_id))


def actor_name():
    return g.profile.get("full_name") or g.profile.get("username")


def find_asset(tag):
    rows = db().table("assets").select("*").ilike("asset_tag", tag).limit(5).execute().data or []
    for row in rows:
        if (row.get("asset_tag") or "").upper() == tag.upper():
            return row
    return None


# ------------------------------------------------------------------ #
#  Lists: My Tickets / Ticket Queue / Assigned Tickets               #
# ------------------------------------------------------------------ #
def read_filters(default_assign="all"):
    a = request.args
    page = a.get("page", "1")
    category = a.get("category", "")
    return {
        "q": clean_search(a.get("q", "")),
        "status": a.get("status", "").upper(),
        "priority": a.get("priority", "").upper(),
        "category": category if category.isdigit() else "",
        "assign": a.get("assign", default_assign),
        "overdue": a.get("overdue") == "1",
        "page": max(int(page), 1) if page.isdigit() else 1,
    }


def render_list(scope, heading, subtitle, default_assign="all", category_errors=None, category_values=None):
    f = read_filters(default_assign)
    uid = g.profile["user_id"]

    query = db().table("ticket_details").select(LIST_COLS, count="exact")
    if scope == "mine":
        query = query.eq("requester_id", uid)
    elif scope == "assigned":
        query = query.eq("assigned_staff_id", uid)

    if f["status"] in TICKET_STATUSES:
        query = query.eq("status", f["status"])
    elif f["status"] == "ACTIVE":
        query = query.in_("status", list(ACTIVE_STATUSES))
    if f["priority"] in PRIORITIES:
        query = query.eq("priority", f["priority"])
    if f["category"]:
        query = query.eq("category_id", int(f["category"]))
    if scope == "queue":
        if f["assign"] == "unassigned":
            query = query.is_("assigned_staff_id", "null")
        elif f["assign"] == "assigned":
            query = query.filter("assigned_staff_id", "not.is", "null")
    if f["overdue"]:
        query = query.eq("is_overdue", True)
    if f["q"]:
        s = f["q"]
        query = query.or_(
            f"ticket_number.ilike.%{s}%,title.ilike.%{s}%,requester_name.ilike.%{s}%,asset_tag.ilike.%{s}%"
        )

    if scope == "mine":
        query = query.order("created_at", desc=True)
    else:
        # most urgent first (a ticket that waited past its response target moves up),
        # then the earliest deadline, then the oldest ticket
        query = query.order("queue_rank").order("created_at").order("ticket_id")

    offset = (f["page"] - 1) * PAGE_SIZE
    result = query.range(offset, offset + PAGE_SIZE - 1).execute()
    rows = result.data or []
    total = getattr(result, "count", None)
    if not isinstance(total, int):
        total = offset + len(rows)
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)

    base_args = {k: v for k, v in f.items() if k != "page" and v not in ("", False, None)}
    if base_args.get("overdue"):
        base_args["overdue"] = "1"

    return render_template(
        "tickets_list.html", rows=rows, f=f, scope=scope, heading=heading,
        subtitle=subtitle, total=total, page=f["page"], pages=pages,
        base_args=base_args, categories=list_categories(active_only=False),
        endpoint="tickets.queue" if scope == "queue" else request.endpoint, category_errors=category_errors, category_values=category_values,
    )


@bp.route("/tickets")
@role_required(ROLE_REQUESTER)
def mine():
    return render_list("mine", "My Tickets", "Every concern you have reported.")


@bp.route("/queue")
@role_required(ROLE_STAFF, ROLE_ADMIN)
def queue():
    if role_of(g.profile) == ROLE_ADMIN:
        return render_list("queue", "All Tickets",
                           "Review, assign and follow every ticket.", "all")
    return render_list("queue", "Ticket Queue",
                       "Pick up new tickets. Most urgent first, then oldest. Tickets that wait too long move up.", "all")


@bp.route("/assigned")
@role_required(ROLE_STAFF)
def assigned():
    return render_list("assigned", "Assigned Tickets", "Tickets assigned to you.", "all")


# ------------------------------------------------------------------ #
#  Submitting a ticket                                               #
# ------------------------------------------------------------------ #
def parse_ticket_form(form, category_map):
    errors = {}
    title = cap_first(form.get("title", ""))
    description = fix_text(form.get("description", ""))
    priority = form.get("priority", "").upper()
    category = form.get("category_id", "")
    tag = form.get("asset_tag", "").strip().upper()
    asset = None
    if tag:
        if not TAG_RE.match(tag):
            errors["asset_tag"] = "Asset tags use letters, numbers and - . _ only."
        else:
            asset = find_asset(tag)
            if not asset:
                errors["asset_tag"] = ("We could not find that asset tag. Check the label "
                                       "on the equipment, or leave this empty.")
    location = ""
    if asset and asset.get("location") and not form.get("building"):
        location = asset["location"]
    else:
        try:
            location = location_text(form)
        except ValueError as exc:
            errors["location"] = str(exc)

    values = {"title": title, "location": location, "description": description,
              "priority": priority, "category_id": category, "asset_tag": tag}
    check_text(errors, "title", title, "ticket title", 5, 120)
    check_text(errors, "description", description, "description", 10, 4000)
    if category not in category_map:
        errors["category_id"] = "Please select a category."
    if priority not in PRIORITIES:
        errors["priority"] = "Please select a priority."
    return values, errors, asset


def check_outage(row):
    """Several people reporting the same problem in the same place = probably an outage."""
    try:
        threshold = max(int(get_settings().get("outage_threshold", "3")), 2)
        since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        place = (row["location"] or "").replace("%", "").replace("_", " ")
        same = (
            db().table("tickets").select("ticket_id")
            .eq("category_id", row["category_id"]).ilike("location", place)
            .gte("created_at", since).in_("status", list(ACTIVE_STATUSES))
            .limit(100).execute()
        ).data or []
        if len(same) == threshold:
            notify_roles(
                [ROLE_ADMIN, ROLE_STAFF], "Possible outage",
                f"{threshold} people reported the same kind of problem at "
                f"{row['location']} in the last 24 hours. Open this ticket to assign ICT Staff.",
                row["ticket_id"],
            )
    except Exception:
        current_app.logger.exception("Outage check failed")


def create_ticket(requester_id, created_by, source, values, asset):
    """Tickets are accepted at any hour. The ticket is saved, then given to a technician who is
    on duty and online (if there is one); otherwise it waits in the queue. Response targets count
    office hours only."""
    now = datetime.now(timezone.utc)
    after_hours = not is_open_at(now)
    row = db().table("tickets").insert({
        "requester_id": requester_id, "created_by": created_by, "source": source,
        "category_id": int(values["category_id"]), "title": values["title"],
        "description": values["description"], "location": values["location"],
        "priority": values["priority"], "after_hours": after_hours,
        "due_at": add_working_hours(now, sla_hours(values["priority"])).isoformat(),
        "response_due_at": add_working_hours(now, response_hours(values["priority"])).isoformat(),
        "asset_id": asset["asset_id"] if asset else None,
    }).execute().data[0]
    ticket_id, number = row["ticket_id"], row["ticket_number"]

    note = "Ticket submitted" if source == "WEB" else f"Ticket logged by ICT staff ({SOURCES[source].lower()})"
    record_history(ticket_id, created_by, "CREATED", None, "OPEN", note)

    assigned_to = None
    try:
        assign_waiting_tickets()
        assigned = db().table("tickets").select("assigned_staff_id").eq("ticket_id", ticket_id).single().execute().data
        if assigned.get("assigned_staff_id"):
            assigned_to = load_profile(assigned["assigned_staff_id"])
    except Exception:
        current_app.logger.exception("Automatic assignment failed")

    notice = ""
    if not assigned_to:
        notify_roles([ROLE_STAFF, ROLE_ADMIN], f"New ticket {number}",
                     f"{values['title']} ({PRIORITIES[values['priority']]} priority)"
                     + (" - received outside office hours" if after_hours else ""), ticket_id)
        if after_hours:
            why = f"Our ICT office is closed right now (open {office_summary()})."
        elif setting_on("auto_assign"):
            why = "All technicians are busy or away right now."
        else:
            why = "Your ticket is waiting for a technician to pick it up."
        notice = (f"{why} Your ticket is in the queue by priority ({PRIORITIES[values['priority']]}) and will be "
                  f"picked up in order. We expect a first response by {fmt_dt(row['response_due_at'])} "
                  f"({tz_label()}). Response times count office hours only.")
        if values["priority"] == "URGENT":
            alert_admins(f"Urgent ticket {number} is waiting",
                         f"\"{values['title']}\" is urgent and no technician could take it "
                         f"{'(office closed)' if after_hours else '(ICT Staff unavailable or at capacity)'}. Open this ticket to assign ICT Staff.",
                         ticket_id)
    msg = f"We received your ticket \"{values['title']}\"."
    if assigned_to:
        msg += f" {assigned_to['full_name']} has been assigned to help you."
    elif notice and setting_on("after_hours_reply"):
        msg += " " + notice
    notify_user(requester_id, f"Ticket {number} received", msg + " You will be updated here and by email.", ticket_id)
    check_outage({**row, "location": values["location"], "category_id": int(values["category_id"])})
    row["queue_notice"] = notice if setting_on("after_hours_reply") else ""
    return row


def priority_options():
    return {k: f"{v} - {PRIORITY_HELP[k]}" for k, v in PRIORITIES.items()}


@bp.route("/tickets/new", methods=["GET", "POST"])
@role_required(ROLE_REQUESTER)
def new_ticket():
    categories = list_categories()
    category_map = {str(c["category_id"]): c["category_name"] for c in categories}
    errors, values = {}, {}
    uid = g.profile["user_id"]

    if request.method == "GET" and not is_open_at() and setting_on("after_hours_reply"):
        flash(f"Our ICT office is closed right now (open {office_summary()}). You can still send your "
              f"ticket. It joins the queue by priority, and response times count office hours only.", "info")

    if request.method == "GET" and request.args.get("asset"):
        tag = request.args["asset"].strip().upper()
        asset = find_asset(tag) if TAG_RE.match(tag) else None
        if asset:
            values = {"asset_tag": asset["asset_tag"], "location": asset.get("location") or ""}
            flash(f"Reporting a problem with {asset['name']} ({asset['asset_tag']}).", "info")
        else:
            flash("That QR label is not registered. You can still describe the problem below.", "error")

    if request.method == "POST":
        values, errors, asset = parse_ticket_form(request.form, category_map)
        if not errors:
            since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            recent = (
                db().table("tickets").select("ticket_id")
                .eq("requester_id", uid).gte("created_at", since).execute()
            ).data or []
            if len(recent) >= 10:
                errors["form"] = ("You have submitted many tickets in the last hour. "
                                  "Please wait a while before sending another.")
        if not errors:
            try:
                row = create_ticket(uid, uid, "WEB", values, asset)
                flash(f"Ticket {row['ticket_number']} was submitted. Keep this number for reference.", "success")
                if row.get("queue_notice"):
                    flash(row["queue_notice"], "info")
                return back(row["ticket_id"])
            except Exception:
                current_app.logger.exception("Ticket creation failed")
                errors["form"] = ("Could not submit your ticket. Please try again, "
                                  "or tell the ICT office if it keeps happening.")

    return render_template(
        "ticket_new.html", errors=errors, values=values, category_map=category_map,
        priority_options=priority_options(), behalf=None,
    )


@bp.route("/tickets/log", methods=["GET", "POST"])
@role_required(ROLE_STAFF)
def log_ticket():
    """Staff / admin log a ticket for someone who walked in or phoned."""
    categories = list_categories()
    category_map = {str(c["category_id"]): c["category_name"] for c in categories}
    errors, values, results = {}, {}, []
    q = clean_search(request.args.get("q", ""))
    for_id = request.values.get("for", "")
    requester = None

    if for_id:
        person = load_profile(for_id)
        if person and status_of(person) == STATUS_ACTIVE and role_of(person) == ROLE_REQUESTER:
            requester = person
        else:
            flash("That person cannot have tickets logged for them.", "error")
    if not requester and q:
        like = q.replace("%", "")
        results = (
            db().table("users").select("user_id, full_name, username, email, id_number, department")
            .eq("status", STATUS_ACTIVE).eq("role", ROLE_REQUESTER)
            .or_(f"full_name.ilike.%{like}%,username.ilike.%{like}%,email.ilike.%{like}%,id_number.ilike.%{like}%")
            .order("full_name").limit(15).execute()
        ).data or []

    if request.method == "POST" and requester:
        values, errors, asset = parse_ticket_form(request.form, category_map)
        source = request.form.get("source", "").upper()
        if source not in ("WALK_IN", "PHONE", "OTHER"):
            errors["source"] = "Choose how the request was received."
        values["source"] = source
        if not errors:
            try:
                row = create_ticket(requester["user_id"], g.profile["user_id"], source, values, asset)
                flash(f"Ticket {row['ticket_number']} was logged for {requester['full_name']}.", "success")
                return back(row["ticket_id"])
            except Exception:
                current_app.logger.exception("Logging ticket failed")
                errors["form"] = "Could not log the ticket. Please try again."

    return render_template(
        "ticket_log.html", errors=errors, values=values, category_map=category_map,
        priority_options=priority_options(), requester=requester, results=results, q=q,
        sources={k: v for k, v in SOURCES.items() if k != "WEB"},
    )


@bp.route("/tickets/similar")
@login_required
def similar():
    """How many people already reported the same kind of problem in the same place?
    (Only a number is returned. Other people's tickets stay private.)"""
    category, place = request.args.get("category", ""), request.args.get("location", "").strip()
    if not category.isdigit() or len(place) < 2:
        return jsonify(count=0)
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    rows = (
        db().table("tickets").select("ticket_id").eq("category_id", int(category))
        .ilike("location", place.replace("%", "").replace("_", " "))
        .gte("created_at", since).in_("status", list(ACTIVE_STATUSES)).limit(50).execute()
    ).data or []
    return jsonify(count=len(rows))


@bp.route("/scan")
@role_required(ROLE_STAFF, ROLE_REQUESTER)
def scan_page():
    """Built-in camera scanner for the QR labels (see static/js/scan.js)."""
    tag = request.args.get("tag", "").strip()
    if tag:
        if TAG_RE.match(tag):
            return redirect(url_for("tickets.scan", tag=tag.upper()))
        flash("That equipment tag is not valid.", "error")
    return render_template("scan.html")


@bp.route("/r/<tag>")
@login_required
def scan(tag):
    """Target of the QR labels stuck on equipment."""
    asset = find_asset(tag.upper()) if TAG_RE.match(tag) else None
    if not asset:
        flash("That equipment label is not registered in HelpDesk+.", "error")
        return redirect(url_for("dashboard"))
    if role_of(g.profile) == ROLE_REQUESTER:
        return redirect(url_for("tickets.new_ticket", asset=asset["asset_tag"]))
    return redirect(url_for("assets.detail", asset_id=asset["asset_id"]))


# ------------------------------------------------------------------ #
#  Ticket details                                                    #
# ------------------------------------------------------------------ #
@bp.route("/ticket/<int:ticket_id>")
@login_required
def detail(ticket_id):
    ticket = require_ticket(ticket_id)
    role = role_of(g.profile)
    uid = g.profile["user_id"]
    is_team = role in (ROLE_STAFF, ROLE_ADMIN)

    closed = ticket["status"] == "CLOSED"

    def get_history():
        return (db().table("ticket_history").select("*")
                .eq("ticket_id", ticket_id).order("updated_at").execute()).data or []

    def get_comments():
        query = (db().table("ticket_comments").select("*")
                 .eq("ticket_id", ticket_id).order("created_at"))
        if not is_team:
            query = query.eq("is_internal", False)
        return query.execute().data or []

    history, comments, staff = run_parallel(
        get_history, get_comments,
        list_staff if role == ROLE_ADMIN and not closed else (lambda: []),
    )
    people = names_for([h["updated_by"] for h in history] + [c["author_id"] for c in comments])
    status_options = allowed_statuses(role, ticket, uid)
    photos = db().table("tickets").select("resolution_photo,update_photo_ids").eq("ticket_id", ticket_id).single().execute().data
    answered = hours_between(ticket["created_at"], ticket.get("first_response_at"))
    return render_template(
        "ticket_detail.html", t=ticket, history=history, comments=comments,
        people=people, role=role, is_team=is_team, status_options=status_options,
        can_accept=role == ROLE_STAFF and not g.profile.get("on_break") and ticket["status"] == "OPEN" and not ticket["assigned_staff_id"],
        can_update=bool(status_options) or (
            role == ROLE_STAFF and not closed and ticket["assigned_staff_id"] == uid),
        can_comment=not (role == ROLE_REQUESTER and closed),
        can_confirm=role == ROLE_REQUESTER and ticket["status"] == "RESOLVED",
        has_photo=bool(photos.get("resolution_photo")), update_photos=photos["update_photo_ids"],
        staff=staff, action_labels=ACTION_LABELS,
        quick_replies=QUICK_REPLIES.get(role, []), quick_notes=QUICK_NOTES,
        answered_in=fmt_hours(answered) if answered is not None else None,
    )


# ------------------------------------------------------------------ #
#  Actions (all POST)                                                #
# ------------------------------------------------------------------ #
@bp.route("/ticket/<int:ticket_id>/accept", methods=["POST"])
@role_required(ROLE_STAFF)
@guarded
def accept(ticket_id):
    ticket = require_ticket(ticket_id)
    uid = g.profile["user_id"]
    if g.profile.get("on_break"):
        flash("End your break before accepting tickets.", "error")
        return back(ticket_id)
    if ticket["status"] != "OPEN" or ticket["assigned_staff_id"]:
        flash("This ticket has already been taken.", "error")
        return back(ticket_id)

    updates = {"assigned_staff_id": uid, "status": "ASSIGNED"}
    first_response(ticket, updates)
    result = (
        db().table("tickets").update(updates).eq("ticket_id", ticket_id)
        .is_("assigned_staff_id", "null").eq("status", "OPEN").execute()
    )
    if not result.data:
        flash("Someone else just accepted this ticket.", "error")
        return back(ticket_id)

    record_history(ticket_id, uid, "ACCEPTED", "OPEN", "ASSIGNED", f"Accepted by {actor_name()}")
    notify_user(ticket["requester_id"], f"Ticket {ticket['ticket_number']} was accepted",
                f"{actor_name()} accepted your ticket \"{ticket['title']}\" and will work on it.", ticket_id)
    flash("You accepted this ticket. Update its status as you work on it.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/assign", methods=["POST"])
@role_required(ROLE_ADMIN)
@guarded
def assign(ticket_id):
    ticket = require_ticket(ticket_id)
    uid = g.profile["user_id"]
    staff_id = request.form.get("staff_id", "")
    valid = {s["user_id"]: s for s in list_staff()}
    if ticket["status"] == "CLOSED":
        flash("A closed ticket cannot be assigned.", "error")
        return back(ticket_id)
    if staff_id not in valid:
        flash("Please choose a technician.", "error")
        return back(ticket_id)
    if staff_id == ticket["assigned_staff_id"]:
        flash("That technician is already assigned.", "error")
        return back(ticket_id)

    updates = {"assigned_staff_id": staff_id}
    if ticket["status"] == "OPEN" and not ticket["assigned_staff_id"]:
        updates["status"] = "ASSIGNED"
    first_response(ticket, updates)
    if not update_current_ticket(ticket, updates):
        flash("The ticket changed. Review its current assignment.", "error")
        return back(ticket_id)

    name = valid[staff_id].get("full_name")
    record_history(ticket_id, uid, "ASSIGNED", ticket["status"],
                   updates.get("status", ticket["status"]), f"Assigned to {name}")
    audit(uid, "TICKET_ASSIGNED", "ticket", ticket_id, to=name)
    if staff_id != uid:
        notify_user(staff_id, f"Ticket {ticket['ticket_number']} assigned to you",
                    f"\"{ticket['title']}\" ({PRIORITIES[ticket['priority']]} priority) needs your attention.",
                    ticket_id)
    notify_user(ticket["requester_id"], f"Ticket {ticket['ticket_number']} was assigned",
                f"{name} is now handling your ticket \"{ticket['title']}\".", ticket_id)
    flash(f"Ticket assigned to {name}.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/status", methods=["POST"])
@role_required(ROLE_STAFF)
@guarded
def update_status(ticket_id):
    ticket = require_ticket(ticket_id)
    role = role_of(g.profile)
    uid = g.profile["user_id"]
    options = allowed_statuses(role, ticket, uid)
    can_edit = bool(options) or (
        ticket["status"] != "CLOSED"
        and (role == ROLE_ADMIN or ticket["assigned_staff_id"] == uid)
    )
    if not can_edit:
        flash("You cannot update this ticket.", "error")
        return back(ticket_id)

    new_status = request.form.get("status", "").upper() or ticket["status"]
    priority = request.form.get("priority", "").upper() or ticket["priority"]
    notes = fix_text(request.form.get("notes", ""))

    if new_status != ticket["status"] and new_status not in options:
        flash("That status change is not allowed from the current status.", "error")
        return back(ticket_id)
    if priority not in PRIORITIES:
        flash("Invalid priority.", "error")
        return back(ticket_id)
    if len(notes) > 2000:
        flash("Please keep the notes under 2000 characters.", "error")
        return back(ticket_id)
    upload = request.files.get("photo")
    resolving = new_status == "RESOLVED" and ticket["status"] != "RESOLVED"
    if resolving and (len(notes) < 10 or not upload):
        flash("To resolve this ticket, enter at least 10 characters of notes and attach a photo.", "error")
        return back(ticket_id)

    status_changed = new_status != ticket["status"]
    if status_changed and not notes:
        flash("Enter a response in Notes before changing the ticket status.", "error")
        return back(ticket_id)
    priority_changed = priority != ticket["priority"]
    if not (status_changed or priority_changed or notes or upload):
        flash("Nothing to update.", "error")
        return back(ticket_id)

    updates = {}
    first_response(ticket, updates)
    if status_changed:
        updates["status"] = new_status
        if ticket["status"] == "ON HOLD":
            moved = hold_extension(ticket)
            if moved:
                updates["due_at"] = moved
    if priority_changed:
        updates["priority"] = priority
        created = parse_ts(ticket["created_at"])
        if created:
            updates["due_at"] = (created + timedelta(hours=sla_hours(priority))).isoformat()
    if upload:
        try:
            with Image.open(upload.stream) as image:
                if image.format not in ("JPEG", "PNG", "WEBP") or image.width * image.height > 24000000:
                    raise ValueError
                image.thumbnail((1800, 1800))
                photo = io.BytesIO()
                ImageOps.exif_transpose(image).convert("RGB").save(photo, "JPEG", quality=84)
        except (ValueError, OSError, Image.DecompressionBombError):
            flash("Choose a valid JPEG, PNG or WebP photo up to 24 megapixels.", "error")
            return back(ticket_id)
        photo_id = str(uuid.uuid4())
        photo_key = f"{ticket_id}/{photo_id}.jpg"
        if resolving:
            updates.update(resolution_photo=photo_key, resolution_notes=notes)
        else:
            existing = (db().table("tickets").select("update_photo_ids")
                        .eq("ticket_id", ticket_id).single().execute().data["update_photo_ids"])
            updates["update_photo_ids"] = [*existing, photo_id]
        db().storage.from_("resolution-photos").upload(photo_key, photo.getvalue(), {"content-type": "image/jpeg"})
    change = db().table("tickets").update(updates).eq("ticket_id", ticket_id).eq("status", ticket["status"])
    assigned = ticket.get("assigned_staff_id")
    change = change.eq("assigned_staff_id", assigned) if assigned else change.is_("assigned_staff_id", "null")
    if upload and not resolving:
        change = change.eq("update_photo_ids", "{" + ",".join(existing) + "}")
    result = change.execute()
    if not result.data:
        if upload:
            db().storage.from_("resolution-photos").remove([photo_key])
        flash("The ticket changed. Review its latest status before saving.", "error")
        return back(ticket_id)

    if status_changed:
        record_history(ticket_id, uid, "STATUS_CHANGE", ticket["status"], new_status, notes or None)
    if priority_changed:
        record_history(ticket_id, uid, "PRIORITY_CHANGE", None, None,
                       f"Priority changed from {PRIORITIES[ticket['priority']]} to {PRIORITIES[priority]}")
    if (notes or upload) and not status_changed:
        record_history(ticket_id, uid, "NOTE", ticket["status"], ticket["status"], notes or "Photo attached.")

    if status_changed:
        label = STATUS_LABELS[new_status]
        text = f"Your ticket \"{ticket['title']}\" is now {label.lower()}."
        if new_status == "RESOLVED":
            text += " Please confirm that it is solved, or re-open it if the problem continues."
        elif new_status == "ON HOLD" and notes:
            text += f" We are waiting for you: {notes[:200]}"
        elif notes:
            text += f" Note from {actor_name()}: {notes[:200]}"
        notify_user(ticket["requester_id"], f"Ticket {ticket['ticket_number']}: {label}", text, ticket_id,
                    email=new_status in ("RESOLVED", "CLOSED", "IN PROGRESS", "ON HOLD"))
    elif notes:
        notify_user(ticket["requester_id"], f"Update on {ticket['ticket_number']}",
                    f"{actor_name()}: {notes[:200]}", ticket_id, email=False)
    flash("Ticket updated.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/comment", methods=["POST"])
@login_required
@guarded
def add_comment(ticket_id):
    ticket = require_ticket(ticket_id)
    role = role_of(g.profile)
    uid = g.profile["user_id"]
    is_team = role in (ROLE_STAFF, ROLE_ADMIN)
    body = fix_text(request.form.get("body", ""))
    internal = is_team and request.form.get("internal") == "on"

    if role == ROLE_REQUESTER and ticket["status"] == "CLOSED":
        flash("This ticket is closed. Open a new ticket if you need more help.", "error")
        return back(ticket_id)
    if not body or len(body) > 2000:
        flash("Please write a message (up to 2000 characters).", "error")
        return back(ticket_id)

    db().table("ticket_comments").insert({
        "ticket_id": ticket_id, "author_id": uid, "body": body, "is_internal": internal,
    }).execute()                                   # the message itself is saved first

    try:                                           # follow-up steps must never lose the message
        updates = {}
        if is_team and ticket["assigned_staff_id"] in (None, uid) and not internal:
            first_response(ticket, updates)

        # A reply from the requester ends the waiting time.
        if role == ROLE_REQUESTER and ticket["status"] == "ON HOLD":
            before_hold = stage_before_hold(ticket)
            updates["status"] = ("IN PROGRESS" if ticket["assigned_staff_id"] and before_hold == "OPEN"
                                 else before_hold)
            moved = hold_extension(ticket)
            if moved:
                updates["due_at"] = moved
        if updates and update_current_ticket(ticket, updates) and "status" in updates:
            record_history(ticket_id, uid, "STATUS_CHANGE", "ON HOLD", updates["status"], body)

        if internal:
            pass  # internal notes never notify the requester
        elif is_team:
            notify_user(ticket["requester_id"], f"New message on {ticket['ticket_number']}",
                        f"{actor_name()}: {body[:200]}", ticket_id, email=False)
        else:
            text = f"{actor_name()} replied: {body[:200]}"
            if ticket["assigned_staff_id"]:
                notify_user(ticket["assigned_staff_id"], f"Reply on {ticket['ticket_number']}",
                            text, ticket_id, email=False)
            else:
                notify_roles([ROLE_STAFF, ROLE_ADMIN], f"Reply on {ticket['ticket_number']}", text, ticket_id)
    except Exception:
        current_app.logger.exception("Message %s was saved, but a follow-up step failed", ticket_id)
    flash("Your message was added.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/close", methods=["POST"])
@role_required(ROLE_REQUESTER)
@guarded
def close_ticket(ticket_id):
    ticket = require_ticket(ticket_id)
    uid = g.profile["user_id"]
    if ticket["status"] != "RESOLVED":
        flash("Only a resolved ticket can be confirmed.", "error")
        return back(ticket_id)

    rating = request.form.get("rating", "")
    feedback = fix_text(request.form.get("feedback", ""))
    if not feedback or len(feedback) > 500:
        flash("Enter a closing response of up to 500 characters.", "error")
        return back(ticket_id)
    updates = {"status": "CLOSED", "feedback": feedback}
    if rating:
        if rating not in ("1", "2", "3", "4", "5"):
            flash("Please choose a rating from 1 to 5.", "error")
            return back(ticket_id)
        updates.update(rating=int(rating), feedback=feedback or None, rated_at=now_iso())

    if not update_current_ticket(ticket, updates):
        flash("The ticket changed. Review its current status.", "error")
        return back(ticket_id)
    record_history(ticket_id, uid, "CLOSED", "RESOLVED", "CLOSED",
                   feedback)
    if ticket["assigned_staff_id"]:
        extra = f" Rating: {rating}/5." if rating else ""
        notify_user(ticket["assigned_staff_id"], f"Ticket {ticket['ticket_number']} closed",
                    f"The requester confirmed the problem is solved.{extra}", ticket_id, email=False)
    flash("Thank you. The ticket is now closed.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/reopen", methods=["POST"])
@role_required(ROLE_REQUESTER)
@guarded
def reopen(ticket_id):
    ticket = require_ticket(ticket_id)
    uid = g.profile["user_id"]
    reason = fix_text(request.form.get("reason", ""))
    if ticket["status"] != "RESOLVED":
        flash("Only a resolved ticket can be re-opened.", "error")
        return back(ticket_id)
    if not 10 <= len(reason) <= 2000:
        flash("Please explain what is still not working (at least 10 characters).", "error")
        return back(ticket_id)

    new_status = "IN PROGRESS" if ticket["assigned_staff_id"] else "OPEN"
    if not update_current_ticket(ticket, {"status": new_status}):
        flash("The ticket changed. Review its current status.", "error")
        return back(ticket_id)
    record_history(ticket_id, uid, "REOPENED", "RESOLVED", new_status, reason)
    text = f"The requester re-opened it: {reason[:200]}"
    if ticket["assigned_staff_id"]:
        notify_user(ticket["assigned_staff_id"], f"Ticket {ticket['ticket_number']} re-opened", text, ticket_id)
    else:
        notify_roles([ROLE_STAFF, ROLE_ADMIN], f"Ticket {ticket['ticket_number']} re-opened", text, ticket_id)
    flash("Your ticket was re-opened.", "success")
    return back(ticket_id)

@bp.get("/ticket/<int:ticket_id>/resolution-photo")
@login_required
def resolution_photo(ticket_id):
    require_ticket(ticket_id)
    row = db().table("tickets").select("resolution_photo").eq("ticket_id", ticket_id).single().execute().data
    if not row or not re.fullmatch(rf"{ticket_id}/[a-f0-9-]{{36}}\.jpg", row.get("resolution_photo") or ""):
        abort(404)
    return send_ticket_photo(row["resolution_photo"])


@bp.get("/ticket/<int:ticket_id>/update-photo/<uuid:photo_id>")
@login_required
def update_photo(ticket_id, photo_id):
    require_ticket(ticket_id)
    row = db().table("tickets").select("update_photo_ids").eq("ticket_id", ticket_id).single().execute().data
    if str(photo_id) not in row["update_photo_ids"]:
        abort(404)
    return send_ticket_photo(f"{ticket_id}/{photo_id}.jpg")


def send_ticket_photo(key):
    data = db().storage.from_("resolution-photos").download(key)
    response = send_file(io.BytesIO(data), mimetype="image/jpeg")
    response.headers["Cache-Control"] = "private, no-store"
    return response

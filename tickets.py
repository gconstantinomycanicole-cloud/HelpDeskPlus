"""Tickets: submit, list, queue, accept, assign, update, comment, close, reopen."""
from datetime import datetime, timedelta, timezone

from flask import (
    Blueprint, abort, current_app, flash, g, redirect, render_template,
    request, session, url_for,
)

from core import *  # noqa: F401,F403

bp = Blueprint("tickets", __name__)

LIST_COLS = (
    "ticket_id, ticket_number, title, status, priority, created_at, due_at, "
    "is_overdue, category_name, requester_name, staff_name, assigned_staff_id"
)
ACTION_LABELS = {
    "CREATED": "Ticket submitted", "ACCEPTED": "Accepted by technician",
    "ASSIGNED": "Assigned", "STATUS_CHANGE": "Status changed",
    "PRIORITY_CHANGE": "Priority changed", "NOTE": "Progress note",
    "REOPENED": "Re-opened by requester", "CLOSED": "Closed",
}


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
    role = role_of(g.profile)
    if role == ROLE_REQUESTER and ticket["requester_id"] != g.profile["user_id"]:
        abort(404)  # do not reveal that the ticket exists
    return ticket


def allowed_statuses(role, ticket, uid):
    """Statuses the current user may move this ticket to."""
    status, assigned = ticket["status"], ticket["assigned_staff_id"]
    if role == ROLE_ADMIN:
        options = [s for s in TICKET_STATUSES if s != status]
        if not assigned:                      # needs a technician first
            options = [s for s in options if s in ("OPEN", "CLOSED")]
        return options
    if role == ROLE_STAFF and assigned == uid:
        return {
            "ASSIGNED": ["IN PROGRESS", "RESOLVED"],
            "IN PROGRESS": ["RESOLVED", "ASSIGNED"],
            "RESOLVED": ["IN PROGRESS"],
        }.get(status, [])
    return []


def first_response(ticket, updates):
    if not ticket.get("first_response_at"):
        updates["first_response_at"] = now_iso()


def back(ticket_id):
    return redirect(url_for("tickets.detail", ticket_id=ticket_id))


def actor_name():
    return g.profile.get("full_name") or g.profile.get("username")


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


def render_list(scope, heading, subtitle, default_assign="all"):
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
            f"ticket_number.ilike.%{s}%,title.ilike.%{s}%,requester_name.ilike.%{s}%"
        )

    if scope == "mine":
        query = query.order("created_at", desc=True)
    else:
        query = query.order("due_at").order("created_at", desc=True)

    offset = (f["page"] - 1) * PAGE_SIZE
    result = query.range(offset, offset + PAGE_SIZE - 1).execute()
    rows = result.data or []
    total = getattr(result, "count", None)
    if not isinstance(total, int):
        total = offset + len(rows)
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)

    base_args = {
        k: v for k, v in f.items()
        if k != "page" and v not in ("", False, None)
    }
    if base_args.get("overdue"):
        base_args["overdue"] = "1"

    return render_template(
        "tickets_list.html", rows=rows, f=f, scope=scope, heading=heading,
        subtitle=subtitle, total=total, page=f["page"], pages=pages,
        base_args=base_args, categories=list_categories(active_only=False),
        endpoint=request.endpoint,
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
                       "Pick up new tickets. Oldest deadline first.", "unassigned")


@bp.route("/assigned")
@role_required(ROLE_STAFF, ROLE_ADMIN)
def assigned():
    return render_list("assigned", "Assigned Tickets",
                       "Tickets assigned to you.", "all")


# ------------------------------------------------------------------ #
#  Submit a ticket                                                   #
# ------------------------------------------------------------------ #
@bp.route("/tickets/new", methods=["GET", "POST"])
@role_required(ROLE_REQUESTER)
def new_ticket():
    categories = list_categories()
    category_map = {str(c["category_id"]): c["category_name"] for c in categories}
    errors, values = {}, {}
    uid = g.profile["user_id"]

    if request.method == "POST":
        f = request.form
        title = cap_first(f.get("title", ""))
        location = cap_first(f.get("location", ""))
        description = clean_multiline(f.get("description", ""))
        priority = f.get("priority", "").upper()
        category = f.get("category_id", "")
        values = {"title": title, "location": location, "description": description,
                  "priority": priority, "category_id": category}

        check_text(errors, "title", title, "ticket title", 5, 120)
        check_text(errors, "location", location, "location", 2, 120)
        check_text(errors, "description", description, "description", 10, 4000)
        if category not in category_map:
            errors["category_id"] = "Please select a category."
        if priority not in PRIORITIES:
            errors["priority"] = "Please select a priority."

        if not errors:
            since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            recent = (
                db().table("tickets").select("ticket_id")
                .eq("requester_id", uid).gte("created_at", since).execute()
            ).data or []
            if len(recent) >= 10:
                errors["form"] = (
                    "You have submitted many tickets in the last hour. "
                    "Please wait a while before sending another."
                )

        if not errors:
            try:
                due = datetime.now(timezone.utc) + timedelta(hours=sla_hours(priority))
                row = db().table("tickets").insert({
                    "requester_id": uid, "category_id": int(category),
                    "title": title, "description": description,
                    "location": location, "priority": priority,
                    "due_at": due.isoformat(),
                }).execute().data[0]
                record_history(row["ticket_id"], uid, "CREATED", None, "OPEN",
                               "Ticket submitted")
                number = row["ticket_number"]
                notify_roles(
                    [ROLE_STAFF, ROLE_ADMIN], f"New ticket {number}",
                    f"{title} ({PRIORITIES[priority]} priority)", row["ticket_id"],
                )
                notify_user(
                    uid, f"Ticket {number} received",
                    f"We received your ticket \"{title}\". You will be updated "
                    f"here and by email as it moves forward.", row["ticket_id"],
                )
                flash(f"Ticket {number} was submitted. Keep this number for reference.",
                      "success")
                return back(row["ticket_id"])
            except Exception:
                current_app.logger.exception("Ticket creation failed")
                errors["form"] = "Could not submit your ticket. Please try again."

    return render_template(
        "ticket_new.html", errors=errors, values=values, category_map=category_map,
    )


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

    history = (
        db().table("ticket_history").select("*")
        .eq("ticket_id", ticket_id).order("updated_at").execute()
    ).data or []
    comment_query = (
        db().table("ticket_comments").select("*")
        .eq("ticket_id", ticket_id).order("created_at")
    )
    if not is_team:
        comment_query = comment_query.eq("is_internal", False)
    comments = comment_query.execute().data or []

    people = names_for(
        [h["updated_by"] for h in history] + [c["author_id"] for c in comments]
    )
    status_options = allowed_statuses(role, ticket, uid)
    closed = ticket["status"] == "CLOSED"

    staff = []
    if role == ROLE_ADMIN and not closed:
        staff = list_staff()
        if not any(s["user_id"] == uid for s in staff):
            staff.append({"user_id": uid, "full_name": g.profile.get("full_name") or "Me",
                          "username": g.profile.get("username")})

    return render_template(
        "ticket_detail.html", t=ticket, history=history, comments=comments,
        people=people, role=role, is_team=is_team, status_options=status_options,
        can_accept=is_team and ticket["status"] == "OPEN" and not ticket["assigned_staff_id"],
        can_update=bool(status_options) or (
            is_team and not closed and (role == ROLE_ADMIN or ticket["assigned_staff_id"] == uid)),
        can_comment=not (role == ROLE_REQUESTER and closed),
        can_confirm=role == ROLE_REQUESTER and ticket["status"] == "RESOLVED",
        staff=staff, action_labels=ACTION_LABELS,
    )


# ------------------------------------------------------------------ #
#  Actions (all POST)                                                #
# ------------------------------------------------------------------ #
@bp.route("/ticket/<int:ticket_id>/accept", methods=["POST"])
@role_required(ROLE_STAFF, ROLE_ADMIN)
def accept(ticket_id):
    ticket = require_ticket(ticket_id)
    uid = g.profile["user_id"]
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

    record_history(ticket_id, uid, "ACCEPTED", "OPEN", "ASSIGNED",
                   f"Accepted by {actor_name()}")
    notify_user(
        ticket["requester_id"], f"Ticket {ticket['ticket_number']} was accepted",
        f"{actor_name()} accepted your ticket \"{ticket['title']}\" and will work on it.",
        ticket_id,
    )
    flash("You accepted this ticket. Update its status as you work on it.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/assign", methods=["POST"])
@role_required(ROLE_ADMIN)
def assign(ticket_id):
    ticket = require_ticket(ticket_id)
    uid = g.profile["user_id"]
    staff_id = request.form.get("staff_id", "")
    valid = {s["user_id"]: s for s in list_staff()}
    valid[uid] = {"user_id": uid, "full_name": actor_name()}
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
    if ticket["status"] == "OPEN":
        updates["status"] = "ASSIGNED"
    first_response(ticket, updates)
    db().table("tickets").update(updates).eq("ticket_id", ticket_id).execute()

    name = valid[staff_id].get("full_name")
    record_history(ticket_id, uid, "ASSIGNED", ticket["status"],
                   updates.get("status", ticket["status"]), f"Assigned to {name}")
    audit(uid, "TICKET_ASSIGNED", "ticket", ticket_id, to=name)
    if staff_id != uid:
        notify_user(staff_id, f"Ticket {ticket['ticket_number']} assigned to you",
                    f"\"{ticket['title']}\" ({PRIORITIES[ticket['priority']]} priority) "
                    f"needs your attention.", ticket_id)
    notify_user(ticket["requester_id"], f"Ticket {ticket['ticket_number']} was assigned",
                f"{name} is now handling your ticket \"{ticket['title']}\".", ticket_id)
    flash(f"Ticket assigned to {name}.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/status", methods=["POST"])
@role_required(ROLE_STAFF, ROLE_ADMIN)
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
    notes = clean_multiline(request.form.get("notes", ""))

    if new_status != ticket["status"] and new_status not in options:
        flash("That status change is not allowed from the current status.", "error")
        return back(ticket_id)
    if priority not in PRIORITIES:
        flash("Invalid priority.", "error")
        return back(ticket_id)
    if len(notes) > 2000:
        flash("Please keep the notes under 2000 characters.", "error")
        return back(ticket_id)
    if new_status == "RESOLVED" and ticket["status"] != "RESOLVED" and len(notes) < 10:
        flash("Please describe how the problem was resolved (at least 10 characters).", "error")
        return back(ticket_id)

    status_changed = new_status != ticket["status"]
    priority_changed = priority != ticket["priority"]
    if not (status_changed or priority_changed or notes):
        flash("Nothing to update.", "error")
        return back(ticket_id)

    updates = {}
    first_response(ticket, updates)
    if status_changed:
        updates["status"] = new_status
        if new_status == "RESOLVED":
            updates["resolution_notes"] = notes
    if priority_changed:
        updates["priority"] = priority
        created = parse_ts(ticket["created_at"])
        if created:
            updates["due_at"] = (created + timedelta(hours=sla_hours(priority))).isoformat()
    db().table("tickets").update(updates).eq("ticket_id", ticket_id).execute()

    if status_changed:
        record_history(ticket_id, uid, "STATUS_CHANGE", ticket["status"], new_status,
                       notes or None)
    if priority_changed:
        record_history(ticket_id, uid, "PRIORITY_CHANGE", None, None,
                       f"Priority changed from {PRIORITIES[ticket['priority']]} "
                       f"to {PRIORITIES[priority]}")
    if notes and not status_changed:
        record_history(ticket_id, uid, "NOTE", ticket["status"], ticket["status"], notes)

    if status_changed:
        label = STATUS_LABELS[new_status]
        text = f"Your ticket \"{ticket['title']}\" is now {label.lower()}."
        if new_status == "RESOLVED":
            text += " Please confirm that it is solved, or re-open it if the problem continues."
        elif notes:
            text += f" Note from {actor_name()}: {notes[:200]}"
        notify_user(ticket["requester_id"],
                    f"Ticket {ticket['ticket_number']}: {label}", text, ticket_id,
                    email=new_status in ("RESOLVED", "CLOSED", "IN PROGRESS"))
    elif notes:
        notify_user(ticket["requester_id"], f"Update on {ticket['ticket_number']}",
                    f"{actor_name()}: {notes[:200]}", ticket_id, email=False)
    flash("Ticket updated.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/comment", methods=["POST"])
@login_required
def add_comment(ticket_id):
    ticket = require_ticket(ticket_id)
    role = role_of(g.profile)
    uid = g.profile["user_id"]
    is_team = role in (ROLE_STAFF, ROLE_ADMIN)
    body = clean_multiline(request.form.get("body", ""))
    internal = is_team and request.form.get("internal") == "on"

    if role == ROLE_REQUESTER and ticket["status"] == "CLOSED":
        flash("This ticket is closed. Open a new ticket if you need more help.", "error")
        return back(ticket_id)
    if not body or len(body) > 2000:
        flash("Please write a message (up to 2000 characters).", "error")
        return back(ticket_id)

    db().table("ticket_comments").insert({
        "ticket_id": ticket_id, "author_id": uid, "body": body, "is_internal": internal,
    }).execute()

    if is_team and ticket["assigned_staff_id"] in (None, uid):
        updates = {}
        first_response(ticket, updates)
        if updates:
            db().table("tickets").update(updates).eq("ticket_id", ticket_id).execute()

    if internal:
        pass  # internal notes never notify the requester
    elif is_team:
        notify_user(ticket["requester_id"], f"New message on {ticket['ticket_number']}",
                    f"{actor_name()}: {body[:200]}", ticket_id, email=False)
    else:
        text = f"{actor_name()} replied: {body[:200]}"
        if ticket["assigned_staff_id"]:
            notify_user(ticket["assigned_staff_id"],
                        f"Reply on {ticket['ticket_number']}", text, ticket_id, email=False)
        else:
            notify_roles([ROLE_STAFF, ROLE_ADMIN], f"Reply on {ticket['ticket_number']}",
                         text, ticket_id)
    flash("Your message was added.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/close", methods=["POST"])
@role_required(ROLE_REQUESTER)
def close_ticket(ticket_id):
    ticket = require_ticket(ticket_id)
    uid = g.profile["user_id"]
    if ticket["status"] != "RESOLVED":
        flash("Only a resolved ticket can be confirmed.", "error")
        return back(ticket_id)

    rating = request.form.get("rating", "")
    feedback = clean_multiline(request.form.get("feedback", ""))
    updates = {"status": "CLOSED"}
    if rating:
        if rating not in ("1", "2", "3", "4", "5"):
            flash("Please choose a rating from 1 to 5.", "error")
            return back(ticket_id)
        if len(feedback) > 500:
            flash("Please keep your feedback under 500 characters.", "error")
            return back(ticket_id)
        updates.update(rating=int(rating), feedback=feedback or None, rated_at=now_iso())

    db().table("tickets").update(updates).eq("ticket_id", ticket_id).execute()
    record_history(ticket_id, uid, "CLOSED", "RESOLVED", "CLOSED",
                   "Requester confirmed the problem is solved")
    if ticket["assigned_staff_id"]:
        extra = f" Rating: {rating}/5." if rating else ""
        notify_user(ticket["assigned_staff_id"], f"Ticket {ticket['ticket_number']} closed",
                    f"The requester confirmed the problem is solved.{extra}",
                    ticket_id, email=False)
    flash("Thank you. The ticket is now closed.", "success")
    return back(ticket_id)


@bp.route("/ticket/<int:ticket_id>/reopen", methods=["POST"])
@role_required(ROLE_REQUESTER)
def reopen(ticket_id):
    ticket = require_ticket(ticket_id)
    uid = g.profile["user_id"]
    reason = clean_multiline(request.form.get("reason", ""))
    if ticket["status"] != "RESOLVED":
        flash("Only a resolved ticket can be re-opened.", "error")
        return back(ticket_id)
    if not 10 <= len(reason) <= 2000:
        flash("Please explain what is still not working (at least 10 characters).", "error")
        return back(ticket_id)

    new_status = "IN PROGRESS" if ticket["assigned_staff_id"] else "OPEN"
    db().table("tickets").update({"status": new_status}).eq("ticket_id", ticket_id).execute()
    record_history(ticket_id, uid, "REOPENED", "RESOLVED", new_status, reason)
    text = f"The requester re-opened it: {reason[:200]}"
    if ticket["assigned_staff_id"]:
        notify_user(ticket["assigned_staff_id"],
                    f"Ticket {ticket['ticket_number']} re-opened", text, ticket_id)
    else:
        notify_roles([ROLE_STAFF, ROLE_ADMIN],
                     f"Ticket {ticket['ticket_number']} re-opened", text, ticket_id)
    flash("Your ticket was re-opened.", "success")
    return back(ticket_id)

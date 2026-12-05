"""Equipment registry with QR labels. Scan a label, report a problem in seconds."""
from campus_locations import BUILDINGS, FIELDS, location_text, location_fields
import uuid
import io
import os
import re
from datetime import datetime, timedelta, timezone

from flask import (
    Blueprint, Response, abort, current_app, flash, g, redirect, render_template,
    request, url_for,
)
from reportlab.graphics import renderPDF, renderSVG
from reportlab.graphics.barcode import qr
from reportlab.graphics.shapes import Drawing
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

from core import *  # noqa: F401,F403

bp = Blueprint("assets", __name__, url_prefix="/assets")


def db():
    return get_admin_client()


def valid_note(note):
    return not note or (len(note) <= 15 and note[0].isupper())


def load_asset(asset_id):
    rows = db().table("assets").select("*").eq("asset_id", asset_id).limit(1).execute().data or []
    if not rows:
        abort(404)
    return rows[0]


def qr_target(tag):
    """The address inside the QR code. Set APP_BASE_URL so printed labels keep working."""
    return safe_app_url("tickets.scan", tag=tag) or url_for("tickets.scan", tag=tag, _external=True)


def qr_drawing(data, size):
    widget = qr.QrCodeWidget(data, barLevel='M')    # M = survives about 15% damage
    x0, y0, x1, y1 = widget.getBounds()
    drawing = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
    drawing.add(widget)
    return drawing


@bp.route("/")
@role_required(ROLE_STAFF, ROLE_ADMIN)
def index():
    q = clean_search(request.args.get("q", ""))
    status = request.args.get("status", "")
    page = request.args.get("page", "1")
    page = max(int(page), 1) if page.isdigit() else 1
    query = db().table("assets").select("*", count="exact")
    if status in ASSET_STATUSES:
        query = query.eq("status", status)
    if q:
        query = query.or_(f"asset_tag.ilike.%{q}%,asset_type.ilike.%{q}%,location.ilike.%{q}%")
    offset = (page - 1) * PAGE_SIZE
    result = query.order("asset_tag").range(offset, offset + PAGE_SIZE - 1).execute()
    rows = result.data or []
    total = getattr(result, "count", None)
    if not isinstance(total, int):
        total = offset + len(rows)
    args = {k: v for k, v in (("q", q), ("status", status)) if v}
    return render_template("assets_list.html", rows=rows, q=q, status=status, page=page,
                           pages=max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1), total=total, args=args)


@bp.route("/new", methods=["GET", "POST"])
@role_required(ROLE_STAFF, ROLE_ADMIN)
def new():
    return equipment_entry(1)


@bp.route("/<int:asset_id>")
@role_required(ROLE_STAFF, ROLE_ADMIN)
def detail(asset_id):
    asset = load_asset(asset_id)
    tickets = (
        db().table("ticket_details")
        .select("ticket_id, ticket_number, title, status, priority, created_at, requester_name")
        .eq("asset_id", asset_id).order("created_at", desc=True).limit(50).execute()
    ).data or []
    since = datetime.now(timezone.utc) - timedelta(days=90)
    recent = sum(1 for t in tickets if (parse_ts(t["created_at"]) or since) >= since)
    return render_template(
        "asset_detail.html", a=asset, tickets=tickets, recent=recent,
        open_count=sum(1 for t in tickets if t["status"] in ACTIVE_STATUSES),
        target=qr_target(asset["asset_tag"]),
        configured=bool(os.getenv("APP_BASE_URL", "").strip()),
    )


@bp.route("/<int:asset_id>/edit", methods=["GET", "POST"])
@role_required(ROLE_STAFF, ROLE_ADMIN)
def edit(asset_id):
    asset = load_asset(asset_id)
    original_place = asset.get("location") or ""
    values = dict(asset, **location_fields(original_place))
    errors = {}
    if request.method == "POST":
        for key in ("asset_type", "status", "notes", *FIELDS):
            values[key] = request.form.get(key, "")
        if values["asset_type"] not in ASSET_TYPES or values["status"] not in ASSET_STATUSES:
            errors["form"] = "Choose a listed equipment type and status."
        location = original_place
        if values["building"] or not original_place:
            try:
                location = location_text(values)
            except ValueError as exc:
                errors["form"] = str(exc)
        if values["notes"] != asset.get("notes") and not valid_note(values["notes"]):
            errors["form"] = "Start the note with a capital letter and use at most 15 characters."
        if not errors:
            try:
                db().table("assets").update({"asset_type":values["asset_type"], "status":values["status"],
                                             "notes":values["notes"] or None, "location":location or None}).eq("asset_id", asset_id).execute()
                audit(g.profile["user_id"], "ASSET_EDITED", "asset", asset_id, tag=values["asset_tag"])
                flash("Equipment saved.", "success")
                return redirect(url_for("assets.detail", asset_id=asset_id))
            except Exception:
                current_app.logger.exception("Asset update failed")
                errors["form"] = "Could not save the equipment."
    return render_template("asset_form.html", errors=errors, values=values, editing=asset, buildings=BUILDINGS)


@bp.route("/<int:asset_id>/qr.svg")
@role_required(ROLE_STAFF, ROLE_ADMIN)
def qr_svg(asset_id):
    asset = load_asset(asset_id)
    svg = renderSVG.drawToString(qr_drawing(qr_target(asset["asset_tag"]), 240))
    return Response(svg, mimetype="image/svg+xml")


@bp.route("/labels.pdf")
@role_required(ROLE_STAFF, ROLE_ADMIN)
def labels():
    """A4 sheet of QR labels (3 x 8) ready to print and cut."""
    ids = [int(i) for i in request.args.getlist("id") if i.isdigit()][:240]
    if not ids and request.args.get("all") != "1":
        # nothing ticked: ask first instead of opening a sheet with every registered item
        flash("Please select at least one piece of equipment first, then click Print QR labels.", "error")
        return redirect(url_for("assets.index"))
    query = db().table("assets").select("*").order("asset_tag")
    if ids:
        query = query.in_("asset_id", ids)
    else:                                   # the "print labels for all" button
        status = request.args.get("status", "")
        if status in ASSET_STATUSES:
            query = query.eq("status", status)
        query = query.limit(240)
    assets = query.execute().data or []
    if not assets:
        flash("Select at least one piece of equipment to print labels for.", "error")
        return redirect(url_for("assets.index"))

    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=A4)
    pdf.setTitle("HelpDesk+ QR labels")
    width, height = A4
    cols, rows, lw, lh = 3, 8, 66 * mm, 34 * mm
    left, top = (width - cols * lw) / 2, height - 14 * mm
    per_page = cols * rows

    for i, a in enumerate(assets):
        if i and i % per_page == 0:
            pdf.showPage()
        slot = i % per_page
        x = left + (slot % cols) * lw
        y = top - (slot // cols + 1) * lh
        pdf.setStrokeColorRGB(0.75, 0.78, 0.85)
        pdf.rect(x + 1.5 * mm, y + 1.5 * mm, lw - 3 * mm, lh - 3 * mm)
        renderPDF.draw(qr_drawing(qr_target(a["asset_tag"]), 25 * mm), pdf, x + 4 * mm, y + 5 * mm)
        pdf.setFillColorRGB(0.05, 0.14, 0.34)
        # Wrap using the printed font metrics, including long unbroken tags.
        text_width = lw - 36 * mm
        for value, font, size, top_mm, height_mm in (
            (a["asset_tag"], "Helvetica-Bold", 9, 29, 7),
            (a.get("asset_type") or a.get("name"), "Helvetica", 8, 22, 4),
            (a.get("location"), "Helvetica", 7, 18, 11),
            ("HelpDesk+ | MPC ICT Support", "Helvetica", 6, 6, 4),
        ):
            text = value or ""
            while True:
                lines = simpleSplit(text, font, size, text_width)
                if (all(pdf.stringWidth(line, font, size) <= text_width for line in lines)
                        and len(lines) * size * 1.15 <= height_mm * mm):
                    break
                size *= 0.92
            pdf.setFont(font, size)
            for n, line in enumerate(lines):
                pdf.drawString(x + 32 * mm, y + top_mm * mm - n * size * 1.15, line)
    pdf.save()
    audit(g.profile["user_id"], "LABELS_PRINTED", "asset", None, count=len(assets))
    return Response(buf.getvalue(), mimetype="application/pdf",
                    headers={"Content-Disposition": "inline; filename=helpdesk-qr-labels.pdf"})



@bp.route("/import", methods=["GET", "POST"])
@role_required(ROLE_STAFF, ROLE_ADMIN)
def bulk_import():
    return equipment_entry(10)


def equipment_entry(limit):
    rows, error = [{} for _ in range(limit)], ""
    if request.method == "POST":
        fields = ("asset_type", "status", "notes", *FIELDS)
        columns = [request.form.getlist(k) for k in fields]
        if not 1 <= len(columns[0]) <= limit or len({len(c) for c in columns}) != 1:
            abort(400)
        rows = [dict(zip(fields, row)) for row in zip(*columns)]
        records = []
        for n, row in enumerate(rows, 1):
            if not any(v for k,v in row.items() if k != "status") and row["status"] in ("","ACTIVE"):
                continue
            try:
                location = location_text(row)
                if row["asset_type"] not in ASSET_TYPES or row["status"] not in ASSET_STATUSES or not valid_note(row["notes"]):
                    raise ValueError("Choose a type and status and start the optional note with a capital letter (15 characters maximum).")
            except ValueError as exc:
                error = f"Row {n}: {exc}"
                break
            records.append({"asset_tag":"MPC-" + uuid.uuid4().hex[:16].upper(), "name":row["asset_type"],
                            "asset_type":row["asset_type"], "location":location,
                            "status":row["status"], "notes":row["notes"] or None})
        if not records and not error:
            error = "Complete at least one equipment entry."
        rows.extend({} for _ in range(limit - len(rows)))
        if not error:
            saved = db().table("assets").insert(records).execute().data
            audit(g.profile["user_id"], "ASSETS_IMPORTED", "asset", None, count=len(saved))
            flash(f"{len(saved)} equipment records added. Their QR labels are ready.", "success")
            return redirect(url_for("assets.detail",asset_id=saved[0]["asset_id"]) if len(saved)==1 else url_for("assets.index"))
    return render_template("assets_import.html", rows=rows, limit=limit, error=error, buildings=BUILDINGS, types=ASSET_TYPES)

@bp.get("/inventory")
@role_required(ROLE_STAFF, ROLE_ADMIN)
def inventory():
    groups = {}
    offset = 0
    while True:
        rows = (db().table("assets").select("asset_id,asset_tag,asset_type,location,status")
                .order("asset_id").range(offset, offset+499).execute().data or [])
        for item in rows:
            location = item.get("location") or ""
            building = location.partition(", ")[0] or "Unspecified"
            building = next((b for b in BUILDINGS if b.casefold() == building.casefold()), building)
            groups.setdefault(building, []).append(item)
        if len(rows) < 500:
            break
        offset += len(rows)
    buildings = set(request.args.getlist("building"))
    statuses = set(request.args.getlist("status"))
    selected = [item for b, items in groups.items() if not buildings or b in buildings for item in items]
    totals = {key:sum(item["status"] == key for item in selected) for key in ASSET_STATUSES}
    listing = {b:[item for item in items if not statuses or item["status"] in statuses]
               for b,items in sorted(groups.items()) if not buildings or b in buildings}
    return render_template("inventory.html", buildings=sorted(groups), listing=listing, totals=totals,
                           selected_buildings=buildings, selected_statuses=statuses)

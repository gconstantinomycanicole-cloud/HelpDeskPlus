"""Equipment registry with QR labels. Scan a label, report a problem in seconds."""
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
from reportlab.pdfgen import canvas

from core import *  # noqa: F401,F403

bp = Blueprint("assets", __name__, url_prefix="/assets")


def db():
    return get_admin_client()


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


def parse_asset(form, editing_id=None):
    errors = {}
    tag = form.get("asset_tag", "").strip().upper()
    name = cap_first(form.get("name", ""))
    kind = form.get("asset_type", "")
    place = cap_first(form.get("location", ""))
    status = form.get("status", "ACTIVE")
    notes = cap_first_ml(form.get("notes", ""))

    if not tag:
        errors["asset_tag"] = "Please enter the asset tag."
    elif not TAG_RE.match(tag):
        errors["asset_tag"] = "2-40 characters: letters, numbers and - . _ only."
    else:
        clash = db().table("assets").select("asset_id, asset_tag").ilike("asset_tag", tag).limit(5).execute().data or []
        if any(r["asset_tag"].upper() == tag and r["asset_id"] != editing_id for r in clash):
            errors["asset_tag"] = "That tag is already used by another asset."
    check_text(errors, "name", name, "equipment name", 2, 80)
    if kind not in ASSET_TYPES:
        errors["asset_type"] = "Choose a type."
    if len(place) > 80:
        errors["location"] = "Please keep the location under 80 characters."
    if status not in ASSET_STATUSES:
        errors["status"] = "Choose a status."
    if len(notes) > 300:
        errors["notes"] = "Please keep the notes under 300 characters."
    return {"asset_tag": tag, "name": name, "asset_type": kind, "location": place,
            "status": status, "notes": notes}, errors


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
        query = query.or_(f"asset_tag.ilike.%{q}%,name.ilike.%{q}%,location.ilike.%{q}%")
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
    errors, values = {}, {"status": "ACTIVE"}
    if request.method == "POST":
        values, errors = parse_asset(request.form)
        if not errors:
            try:
                row = db().table("assets").insert({**values, "notes": values["notes"] or None,
                                                    "location": values["location"] or None}).execute().data[0]
                audit(g.profile["user_id"], "ASSET_CREATED", "asset", row["asset_id"], tag=values["asset_tag"])
                flash("Equipment added. Print its QR label from the asset page.", "success")
                return redirect(url_for("assets.detail", asset_id=row["asset_id"]))
            except Exception:
                current_app.logger.exception("Asset creation failed")
                errors["form"] = "Could not save the equipment."
    return render_template("asset_form.html", errors=errors, values=values, editing=None)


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
    errors, values = {}, {k: asset.get(k) or "" for k in ("asset_tag", "name", "asset_type", "location", "status", "notes")}
    if request.method == "POST":
        values, errors = parse_asset(request.form, editing_id=asset_id)
        if not errors:
            try:
                db().table("assets").update({**values, "notes": values["notes"] or None,
                                             "location": values["location"] or None}).eq("asset_id", asset_id).execute()
                audit(g.profile["user_id"], "ASSET_EDITED", "asset", asset_id, tag=values["asset_tag"])
                flash("Equipment saved.", "success")
                return redirect(url_for("assets.detail", asset_id=asset_id))
            except Exception:
                current_app.logger.exception("Asset update failed")
                errors["form"] = "Could not save the equipment."
    return render_template("asset_form.html", errors=errors, values=values, editing=asset)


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
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(x + 32 * mm, y + lh - 11 * mm, a["asset_tag"][:18])
        pdf.setFillColorRGB(0.1, 0.1, 0.1)
        pdf.setFont("Helvetica", 7.5)
        pdf.drawString(x + 32 * mm, y + lh - 16 * mm, (a["name"] or "")[:30])
        pdf.drawString(x + 32 * mm, y + lh - 20 * mm, (a.get("location") or "")[:30])
        pdf.setFont("Helvetica-Bold", 7)
        pdf.drawString(x + 32 * mm, y + 10 * mm, "Scan to report a problem")
        pdf.setFont("Helvetica", 6.5)
        pdf.setFillColorRGB(0.4, 0.4, 0.45)
        pdf.drawString(x + 32 * mm, y + 6.5 * mm, "HelpDesk+  |  MPC IT Support")
    pdf.save()
    audit(g.profile["user_id"], "LABELS_PRINTED", "asset", None, count=len(assets))
    return Response(buf.getvalue(), mimetype="application/pdf",
                    headers={"Content-Disposition": "inline; filename=helpdesk-qr-labels.pdf"})


@bp.route("/import", methods=["GET", "POST"])
@role_required(ROLE_ADMIN)
def bulk_import():
    """Add many pieces of equipment at once by pasting lines: TAG, Name, Type, Location."""
    errors, text, report = {}, "", None
    if request.method == "POST":
        text = request.form.get("lines", "")
        lines = [ln.strip() for ln in text.replace("\r", "\n").split("\n") if ln.strip()][:300]
        if not lines:
            errors["lines"] = "Paste at least one line."
        else:
            added, problems = 0, []
            existing = {r["asset_tag"].upper() for r in
                        (db().table("assets").select("asset_tag").limit(20000).execute().data or [])}
            batch = []
            for n, line in enumerate(lines, 1):
                parts = [p.strip() for p in line.split(",")]
                if len(parts) < 2:
                    problems.append(f"Line {n}: needs at least a tag and a name.")
                    continue
                tag, name = parts[0].upper(), cap_first(parts[1])
                kind = next((t for t in ASSET_TYPES if len(parts) > 2 and t.lower() == parts[2].lower()), "Other")
                place = cap_first(parts[3]) if len(parts) > 3 else ""
                if not TAG_RE.match(tag):
                    problems.append(f"Line {n}: tag \"{parts[0][:20]}\" is not valid.")
                elif tag in existing:
                    problems.append(f"Line {n}: {tag} already exists.")
                elif not 2 <= len(name) <= 80:
                    problems.append(f"Line {n}: name must be 2-80 characters.")
                else:
                    existing.add(tag)
                    batch.append({"asset_tag": tag, "name": name, "asset_type": kind, "location": place[:80] or None})
            if batch:
                db().table("assets").insert(batch).execute()
                added = len(batch)
                audit(g.profile["user_id"], "ASSETS_IMPORTED", "asset", None, count=added)
            report = {"added": added, "problems": problems[:12], "more": max(len(problems) - 12, 0)}
            if added and not problems:
                flash(f"{added} equipment records added.", "success")
                return redirect(url_for("assets.index"))
    return render_template("assets_import.html", errors=errors, text=text, report=report)
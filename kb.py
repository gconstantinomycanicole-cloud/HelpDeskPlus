"""Help Center: self-help articles that answer common problems before a ticket is needed."""
import re

from flask import (
    Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template,
    request, url_for,
)

from core import *  # noqa: F401,F403

bp = Blueprint("kb", __name__, url_prefix="/help")


def db():
    return get_admin_client()


def is_team():
    return role_of(g.profile) in (ROLE_STAFF, ROLE_ADMIN)


def load_article(article_id):
    rows = db().table("kb_articles").select("*").eq("article_id", article_id).limit(1).execute().data or []
    if not rows:
        abort(404)
    article = rows[0]
    if not article["is_published"] and not is_team():
        abort(404)
    return article


@bp.route("/")
@login_required
def index():
    q = clean_search(request.args.get("q", ""))
    category = request.args.get("category", "")
    query = db().table("kb_articles").select("article_id, title, category_id, is_published, views, helpful_yes, helpful_no")
    if not is_team():
        query = query.eq("is_published", True)
    if category.isdigit():
        query = query.eq("category_id", int(category))
    if q:
        query = query.or_(f"title.ilike.%{q}%,body.ilike.%{q}%")
    rows = query.order("views", desc=True).limit(60).execute().data or []
    cats = {c["category_id"]: c["category_name"] for c in list_categories(active_only=False)}
    return render_template("kb_index.html", rows=rows, cats=cats, q=q, category=category, team=is_team())


@bp.route("/suggest")
@login_required
def suggest():
    """Used by the ticket form: show helpful articles while the person types."""
    q = clean_search(request.args.get("q", ""))
    words = [w for w in re.split(r"\s+", q) if len(w) >= 4][:4]
    if not words:
        return jsonify(items=[])
    clauses = ",".join(f"title.ilike.%{w}%,body.ilike.%{w}%" for w in words)
    query = db().table("kb_articles").select("article_id, title").eq("is_published", True).or_(clauses)
    category = request.args.get("category", "")
    if category.isdigit():
        query = query.eq("category_id", int(category))
    rows = query.order("helpful_yes", desc=True).limit(4).execute().data or []
    return jsonify(items=[{"id": r["article_id"], "title": r["title"],
                           "url": url_for("kb.view", article_id=r["article_id"])} for r in rows])


@bp.route("/<int:article_id>")
@login_required
def view(article_id):
    article = load_article(article_id)
    try:
        db().table("kb_articles").update({"views": (article.get("views") or 0) + 1}) \
            .eq("article_id", article_id).execute()
    except Exception:
        current_app.logger.exception("Could not count the view")
    vote = (db().table("kb_votes").select("helpful").eq("article_id", article_id)
            .eq("user_id", g.profile["user_id"]).limit(1).execute().data or [])
    cats = {c["category_id"]: c["category_name"] for c in list_categories(active_only=False)}
    return render_template("kb_view.html", a=article, cats=cats, my_vote=vote[0]["helpful"] if vote else None,
                           team=is_team())


@bp.route("/<int:article_id>/vote", methods=["POST"])
@role_required(ROLE_REQUESTER)
@guarded
def vote(article_id):
    load_article(article_id)
    helpful = request.form.get("helpful") == "yes"
    db().table("kb_votes").upsert(
        {"article_id": article_id, "user_id": g.profile["user_id"], "helpful": helpful},
        on_conflict="article_id,user_id").execute()
    votes = db().table("kb_votes").select("helpful").eq("article_id", article_id).limit(10000).execute().data or []
    yes = sum(1 for v in votes if v["helpful"])
    db().table("kb_articles").update({"helpful_yes": yes, "helpful_no": len(votes) - yes}) \
        .eq("article_id", article_id).execute()
    flash("Thanks for your feedback.", "success")
    return redirect(url_for("kb.view", article_id=article_id))


def parse_article(form, category_ids):
    errors = {}
    title = cap_first(form.get("title", ""))
    body = cap_first_ml("\n".join(ln.rstrip() for ln in form.get("body", "").replace("\r\n", "\n").split("\n")))
    category = form.get("category_id", "")
    published = form.get("is_published") == "on"
    check_text(errors, "title", title, "article title", 5, 150)
    check_text(errors, "body", body, "article text", 10, 8000)
    if category and category not in category_ids:
        errors["category_id"] = "Choose a category from the list."
    return {"title": title, "body": body, "category_id": category, "is_published": published}, errors


@bp.route("/new", methods=["GET", "POST"])
@role_required(ROLE_STAFF, ROLE_ADMIN)
def new_article():
    cats = {str(c["category_id"]): c["category_name"] for c in list_categories(active_only=False)}
    errors, values = {}, {"is_published": True}

    source = request.args.get("ticket", "")
    if request.method == "GET" and source.isdigit():
        rows = db().table("ticket_details").select("title, category_id, resolution_notes") \
            .eq("ticket_id", int(source)).limit(1).execute().data or []
        if rows:
            values = {"title": rows[0]["title"], "category_id": str(rows[0]["category_id"]),
                      "body": rows[0].get("resolution_notes") or "", "is_published": False}
            flash("Draft created from a resolved ticket. Remove personal details before publishing.", "info")

    if request.method == "POST":
        values, errors = parse_article(request.form, cats)
        if not errors:
            try:
                row = db().table("kb_articles").insert({
                    "title": values["title"], "body": values["body"],
                    "category_id": int(values["category_id"]) if values["category_id"] else None,
                    "is_published": values["is_published"], "created_by": g.profile["user_id"],
                }).execute().data[0]
                audit(g.profile["user_id"], "ARTICLE_CREATED", "article", row["article_id"])
                flash("Article saved.", "success")
                return redirect(url_for("kb.view", article_id=row["article_id"]))
            except Exception:
                current_app.logger.exception("Article creation failed")
                errors["form"] = "Could not save the article."
    return render_template("kb_form.html", errors=errors, values=values, cats=cats, editing=None)


@bp.route("/<int:article_id>/edit", methods=["GET", "POST"])
@role_required(ROLE_STAFF, ROLE_ADMIN)
def edit_article(article_id):
    article = load_article(article_id)
    cats = {str(c["category_id"]): c["category_name"] for c in list_categories(active_only=False)}
    errors = {}
    values = {"title": article["title"], "body": article["body"],
              "category_id": str(article["category_id"] or ""), "is_published": article["is_published"]}
    if request.method == "POST":
        values, errors = parse_article(request.form, cats)
        if not errors:
            try:
                db().table("kb_articles").update({
                    "title": values["title"], "body": values["body"],
                    "category_id": int(values["category_id"]) if values["category_id"] else None,
                    "is_published": values["is_published"],
                }).eq("article_id", article_id).execute()
                audit(g.profile["user_id"], "ARTICLE_EDITED", "article", article_id)
                flash("Article saved.", "success")
                return redirect(url_for("kb.view", article_id=article_id))
            except Exception:
                current_app.logger.exception("Article update failed")
                errors["form"] = "Could not save the article."
    return render_template("kb_form.html", errors=errors, values=values, cats=cats, editing=article)


@bp.route("/<int:article_id>/delete", methods=["POST"])
@role_required(ROLE_ADMIN)
@guarded
def delete_article(article_id):
    load_article(article_id)
    db().table("kb_articles").delete().eq("article_id", article_id).execute()
    audit(g.profile["user_id"], "ARTICLE_DELETED", "article", article_id)
    flash("Article deleted.", "success")
    return redirect(url_for("kb.index"))

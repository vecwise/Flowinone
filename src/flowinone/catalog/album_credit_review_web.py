"""Review and publish album credit evidence through the Catalog."""

from flask import abort, flash, redirect, render_template, request, url_for

from src.file_handler.models import ExternalServiceError

from .album_credit_review import DECISIONS, PAGE_SIZE, REVIEW_STATES, ROLES, AlbumCreditReviewService
from .http import bp, _database


def _filters():
    role = request.args.get("role", "")
    decision = request.args.get("decision", "pending")
    search = request.args.get("q", "").strip()[:200]
    page = request.args.get("page", 1, type=int)
    if role not in {"", *ROLES} or decision not in {"", *REVIEW_STATES} or page < 1:
        abort(400)
    return {"role": role, "decision": decision, "q": search, "page": page}


def _render(service, filters, *, error=None, rule_error=None, submitted_rule=None):
    review = service.page(role=filters["role"], decision=filters["decision"],
                          search=filters["q"], page=filters["page"])
    return render_template("manage.html", management="album-credit-review", title="圖集署名待確認 · Flowinone",
                           review=review, review_filters=filters, review_roles=ROLES,
                           review_decisions=DECISIONS, review_states=REVIEW_STATES,
                           review_error=error, rule_error=rule_error,
                           submitted_rule=submitted_rule,
                           show_rules=request.args.get("rules") == "1" or bool(rule_error)), 400 if error or rule_error else 200


@bp.route("/library/album-credit-review/", methods=["GET", "POST"])
def album_credit_review():
    filters = _filters()
    service = AlbumCreditReviewService(_database())
    error = None
    if request.method == "POST":
        try:
            publish = request.form.getlist("publish")
            if publish:
                if len(publish) != 1 or publish[0] not in request.form.getlist("record_id"):
                    raise ValueError("請選擇一筆已確認的署名。")
                record_id = publish[0]
                revisions = request.form.getlist(f"revision_{record_id}")
                choices = request.form.getlist(f"person_{record_id}")
                if len(revisions) != 1 or len(choices) != 1:
                    raise ValueError("請重新整理後再寫入。")
                changed = service.publish(record_id, revisions[0], choices[0])
                flash("已寫入人物關聯。" if changed else "這筆署名已寫入。", "album-credit-review")
                return redirect(url_for("catalog.album_credit_review", **{**filters, "decision": "published", "page": 1}), code=303)
            ids = request.form.getlist("record_id")
            if not 1 <= len(ids) <= PAGE_SIZE or len(ids) != len(set(ids)):
                raise ValueError("每筆候選只能提交一次。")
            selections = []
            for record_id in ids:
                fields = [request.form.getlist(f"{key}_{record_id}") for key in ("revision", "decision", "person")]
                if any(len(values) != 1 for values in fields):
                    raise ValueError("請重新整理後再儲存。")
                revision, value, person = [values[0] for values in fields]
                selections.append((record_id, revision, value, person.strip()))
            changed = service.save(selections)
        except ValueError as exc:
            error = str(exc)
        except ExternalServiceError:
            error = "無法讀取 Eagle 備註，請確認主要資源庫已開啟。"
        else:
            flash(f"已儲存 {changed} 筆核對決定。", "album-credit-review")
            return redirect(url_for("catalog.album_credit_review", **filters), code=303)
    return _render(service, filters, error=error)


@bp.post("/library/album-credit-review/filename-rules/")
def album_credit_filename_rules():
    filters = _filters()
    service = AlbumCreditReviewService(_database())
    proposal = {key: request.form.get(key, "") for key in ("rule_id", "role", "name", "keywords")}
    action = request.form.get("action", "")
    try:
        stats = service.scan(rule_edit={"action": action, **proposal},
                             rules_revision=request.form.get("rules_revision", ""))
    except (ValueError, ExternalServiceError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "無法讀取 Eagle 備註，請確認主要資源庫已開啟。"
        return _render(service, filters, rule_error=message, submitted_rule=proposal)
    flash(f"已更新檔名比對。{stats['filename_hits']} 筆候選命中規則。",
          "album-credit-filename-rules")
    return redirect(url_for("catalog.album_credit_review", **filters, rules="1") + "#filename-rules", code=303)

"""Per-item decisions on the existing management surface and CSRF boundary."""
from flask import abort, flash, redirect, render_template, request, url_for

from .http import bp, _database
from .media_review import DECISIONS, PAGE_SIZE, STATUSES, MediaReviewChanged, MediaReviewService


def _draft_token(form, item_id):
    values = form.getlist('draft_token_'+item_id)
    if len(values) > 1 or (values and len(values[0]) > 64):
        raise ValueError('草稿識別格式不正確，請重新整理後再試。')
    return values[0] if values else ''


def _page_selections(form, submitted, draft_tokens):
    ids = form.getlist('review_item_id')
    if not 1 <= len(ids) <= PAGE_SIZE or len(ids) != len(set(ids)):
        raise ValueError('請提交本頁的收藏，每筆只能出現一次。')
    selections = []
    for item_id in ids:
        key, revision_key = 'decision_'+item_id, 'revision_'+item_id
        if len(form.getlist(key)) != 1 or len(form.getlist(revision_key)) != 1:
            raise ValueError('每筆收藏只能提交一個分類與版本。')
        submitted[item_id] = form[key]
        draft_tokens[item_id] = _draft_token(form, item_id)
        if form[key]:
            selections.append({'id': item_id, 'decision': form[key], 'revision': form[revision_key],
                               'draft_token': draft_tokens[item_id]})
    return selections


@bp.route('/library/media-review/', methods=['GET', 'POST'])
def media_review():
    try:
        status, q = request.args.get('status', 'pending'), request.args.get('q', '').strip()[:300]
        page = int(request.args.get('page', '1'))
        if status not in STATUSES or page < 1:
            raise ValueError('請選擇有效的確認狀態與頁碼。')
    except ValueError as exc:
        abort(400, description=str(exc))
    service, error, code = MediaReviewService(_database()), None, 200
    submitted, draft_tokens = {}, {}
    if request.method == 'POST':
        try:
            if 'action' in request.form or 'save_item' in request.form:
                if request.form.getlist('action') == ['save_page'] and 'save_item' not in request.form:
                    selections = _page_selections(request.form, submitted, draft_tokens)
                    titles = service.save_many(selections)
                    message = f'已儲存本頁 {len(titles)} 筆選擇；未選擇的項目沒有變更。' if titles else '本頁尚未選擇分類，沒有變更。'
                elif request.form.getlist('save_item') and 'action' not in request.form:
                    selections = _page_selections(request.form, submitted, draft_tokens)
                    selected = [item for item in selections if request.form.getlist('save_item') == [item['id']]]
                    if len(selected) != 1:
                        raise ValueError('請選擇影片、Album 或維持網頁後儲存。')
                    item = selected[0]
                    title = service.save(item['id'], item['decision'], item['revision'])
                    selections = selected
                    message = f'已儲存「{title}」：{DECISIONS[item["decision"]]}。'
                else:
                    raise ValueError('請選擇有效的儲存操作。')
            else:
                # Accept a single-item form already open before the batch UI update.
                for key in ('item_id', 'decision', 'revision'):
                    if len(request.form.getlist(key)) != 1:
                        raise ValueError('每次請儲存一筆收藏的一個決定。')
                submitted[request.form['item_id']] = request.form['decision']
                draft_tokens[request.form['item_id']] = _draft_token(request.form, request.form['item_id'])
                title = service.save(request.form['item_id'], request.form['decision'], request.form['revision'])
                selections = [{'id': request.form['item_id'], 'decision': request.form['decision'],
                               'draft_token': draft_tokens[request.form['item_id']]}]
                message = f'已儲存「{title}」：{DECISIONS[request.form["decision"]]}。'
        except MediaReviewChanged as exc:
            error, code = str(exc), 409
        except LookupError as exc:
            error, code = str(exc), 404
        except ValueError as exc:
            error, code = str(exc), 400
        else:
            flash(message, 'media-review')
            saved_drafts = [{'id': item['id'], 'choice': item['decision'], 'token': item['draft_token']}
                            for item in selections if item['draft_token']]
            if saved_drafts:
                flash({'scope': service.draft_scope, 'items': saved_drafts}, 'media-review-saved')
            return redirect(url_for('catalog.media_review', status=status, q=q, page=page), code=303)
    return render_template('manage.html', management='media-review', title='媒體待確認 · Flowinone',
        media_review=service.page(status=status, q=q, page=page), media_review_error=error,
        review_decisions=DECISIONS, review_statuses=STATUSES, review_submitted=submitted,
        review_draft_tokens=draft_tokens), code

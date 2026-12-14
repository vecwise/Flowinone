"""Management page for the local series preview."""

from math import ceil
from unicodedata import normalize

from flask import abort, flash, g, redirect, render_template, request, url_for

from src.flowinone.web.common import compute_feature_flags

from .aliases import normalized
from .http import _database, bp
from .media import MEDIA_LABELS
from .series import SeriesChanged, SeriesService


PAGE_SIZE = 12


@bp.route('/library/series-preview/', methods=['GET', 'POST'])
def series_preview():
    try:
        page = int(request.args.get('page', '1'))
    except ValueError:
        abort(400, description='請輸入有效的頁碼。')
    if page < 1:
        abort(400, description='請輸入有效的頁碼。')

    q = request.args.get('q', '').strip()[:300]
    needle = normalized(normalize('NFKC', q))
    service = SeriesService(_database())
    error, status = None, 200
    if request.method == 'POST':
        try:
            if len(request.form.getlist('candidate')) != 1 or len(request.form.getlist('series_id')) != 1:
                raise ValueError('請確認一個系列候選。')
            series_id = service.confirm(request.form['candidate'], request.form.getlist('item_id'), request.form['series_id'])
        except SeriesChanged as exc:
            error, status = str(exc), 409
        except ValueError as exc:
            error, status = str(exc), 400
        else:
            flash(series_id, 'series-confirmed')
            return redirect(url_for('catalog.series_preview', q=q or None, page=page) + '#confirmed-series', code=303)

    groups, saved = service.review()
    if needle:
        groups = [group for group in groups if needle in normalized(normalize('NFKC', group['name']))
                  or any(needle in normalized(normalize('NFKC', entry['title'])) for entry in group['entries'])]
    pages = max(1, ceil(len(groups) / PAGE_SIZE))
    page = min(page, pages)
    start = (page - 1) * PAGE_SIZE
    # The shared navigation normally probes Eagle when a template renders.
    g.feature_flags = compute_feature_flags(probe_eagle=False)
    return render_template(
        'manage.html', management='series-preview', title='同系列候選 · Flowinone',
        series_groups=groups[start:start + PAGE_SIZE], series_total=len(groups),
        series_q=q, series_page=page, series_pages=pages, media_labels=MEDIA_LABELS,
        saved_series=saved, series_error=error,
    ), status

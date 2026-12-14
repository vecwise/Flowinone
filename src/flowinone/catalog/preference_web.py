"""Review and remove explicit taste feedback on the management surface."""
from flask import abort, flash, redirect, render_template, request, url_for

from src.flowinone.web.browse_modes import current_mode
from .http import bp, _database
from .inventory import display_time
from .modes import MODE_LABELS, normalize_mode
from .preferences import PreferenceChanged, PreferenceService


@bp.route('/library/preferences/', methods=['GET', 'POST'])
def preference_settings():
    try:
        if len(request.args.getlist('profile_mode')) > 1 or len(request.form.getlist('profile_mode')) > 1:
            raise ValueError('一次只能管理一個模式的偏好。')
        mode = normalize_mode(request.args.get('profile_mode') or current_mode())
        page = int(request.args.get('page', '1'))
        if page < 1:
            raise ValueError('偏好管理頁碼必須是正整數。')
    except ValueError as exc:
        abort(400, description=str(exc))
    service = PreferenceService(_database())
    error, status = None, 200
    if request.method == 'POST':
        try:
            if request.form.get('profile_mode') != mode:
                raise ValueError('操作模式與清單不符，請重新整理後再試。')
            action = request.form.get('action')
            if action == 'cancel':
                item_id = request.form.get('item_id', '')
                if not item_id:
                    raise ValueError('請指定要取消的回饋。')
                service.remove_feedback(mode, request.form.get('revision'), item_id=item_id)
                message = f'已取消 {MODE_LABELS[mode]} 的這筆回饋。'
            elif action == 'reset':
                if request.form.get('confirm_mode') != mode:
                    raise ValueError(f'請先勾選確認重設 {MODE_LABELS[mode]} 的偏好。')
                count = service.remove_feedback(mode, request.form.get('revision'))
                message = f'已重設 {MODE_LABELS[mode]} 的 {count} 筆回饋；其他模式不受影響。'
            else:
                raise ValueError('不支援的偏好管理操作。')
        except PreferenceChanged as exc:
            error, status = str(exc), 409
        except LookupError as exc:
            error, status = str(exc), 404
        except ValueError as exc:
            error, status = str(exc), 400
        else:
            flash(message, 'preferences')
            return redirect(url_for('catalog.preference_settings', profile_mode=mode, page=page), code=303)
    history = service.feedback_page(mode, page)
    for item in history['items']:
        item['updated_display'] = display_time(item['updated_at'])
    return render_template('manage.html', management='preferences', title='偏好管理 · Flowinone',
                           preference_history=history, preference_error=error,
                           preference_mode_label=MODE_LABELS[mode]), status

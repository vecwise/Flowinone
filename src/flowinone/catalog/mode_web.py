"""Human-editable mode rules on the existing management surface."""
from flask import flash, redirect, render_template, request, url_for

from .http import bp, _database
from .modes import ModeService, MODES
from .targets import BrowseTargetService


@bp.route('/library/modes/', methods=['GET', 'POST'])
def mode_settings():
    service = ModeService(_database())
    error, rules = None, service.rules()
    library = BrowseTargetService(_database()).eagle_library()
    library_mode = service.library_modes().get(library, '')
    if request.method == 'POST':
        rules = {mode: {kind: request.form.get(f'{mode}_{kind}', '').splitlines()
                        for kind in ('tags', 'folders', 'domains')} for mode in ('h', 'music')}
        try:
            if request.form.get('action') == 'library':
                service.set_library_mode(request.form.get('library_signature'), request.form.get('library_mode', ''))
            else:
                service.save_rules(rules)
        except ValueError as exc:
            error = str(exc)
        else:
            flash('模式規則已儲存，後續瀏覽與推薦會立即使用新規則。', 'classification')
            return redirect(url_for('catalog.mode_settings'))
    return render_template('manage.html', management='modes', title='瀏覽模式 · Flowinone',
                           mode_rules=rules, mode_error=error, mode_options=MODES,
                           eagle_mode_library=library, eagle_library_mode=library_mode), 400 if error else 200

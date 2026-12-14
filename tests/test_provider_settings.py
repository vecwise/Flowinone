"""Check the optional provider boundary without touching any user configuration."""

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from src.allinone_core.providers import load_profile


def test_invalid_settings_do_not_silently_replace_existing_rules(tmp_path):
    path = tmp_path / "providers.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        load_profile(path)


def test_clean_checkout_and_local_provider_restart(tmp_path):
    core = Path(__file__).resolve().parents[1] / "src" / "allinone_core"
    target = tmp_path / "src" / "allinone_core"
    target.mkdir(parents=True)
    for name in ("__init__", "providers", "sites", "urls", "works"):
        shutil.copyfile(core / f"{name}.py", target / f"{name}.py")

    def inspect():
        script = """
import json
from src.allinone_core.sites import fixed_route, supported_sites
from src.allinone_core.works import work_target
print(json.dumps([fixed_route('www.youtube.com'), fixed_route('media.test'),
                  work_target('https://media.test/video/42'),
                  [entry['route'] for entry in supported_sites()]]))
"""
        return json.loads(subprocess.check_output([sys.executable, "-E", "-c", script], cwd=tmp_path))

    original = inspect()
    assert original == ["video:youtube", None, None, ["video:youtube"]]
    path = tmp_path / ".flowinone_local" / "providers.json"
    path.parent.mkdir()
    path.write_text(json.dumps({
        "routes": {"video:sample": {"site": "Sample", "kind": "video",
                                   "destination": "eagle", "handler": "sample.py"}},
        "adapters": {"media.test": "video:sample"},
        "video_paths": {"media.test": "/video/([0-9]+)"},
    }), encoding="utf-8")
    youtube, route, work, routes = inspect()
    assert youtube == "video:youtube" and route == "video:sample" and route in routes
    assert work == ["video:media.test:42", "media.test", "https://media.test/video/42"]
    path.unlink()
    assert inspect() == original

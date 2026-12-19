import os
from pathlib import Path

import pytest

# Install synthetic routing data before test modules import catalog services.
from src.allinone_core import providers

providers.PROFILE = providers.load_profile(Path(__file__).with_name("provider_fixture.json"))


@pytest.fixture(autouse=True)
def isolate_machine_local_thumbnail_rules(monkeypatch, tmp_path):
    """Public tests never execute a developer's private providers or paths."""
    from src.file_handler.thumbnails import extensions

    monkeypatch.setenv(extensions.LOCAL_PROVIDER_ENV, str(tmp_path / "absent_provider.py"))
    loader = extensions.load_local_provider
    loader.cache_clear()
    yield
    loader.cache_clear()


def pytest_collection_modifyitems(config, items):
    if os.environ.get("FLOWINONE_ONLINE_SMOKE") == "1":
        return
    skip_online = pytest.mark.skip(reason="set FLOWINONE_ONLINE_SMOKE=1 to run public-site smoke tests")
    for item in items:
        if "online" in item.keywords:
            item.add_marker(skip_online)


@pytest.fixture
def automatic_eagle(monkeypatch):
    """Mixed libraries in these fixtures exercise the optional automatic policy."""
    monkeypatch.setattr('src.flowinone.catalog.modes.DEFAULT_EAGLE_POLICY', 'auto')


@pytest.fixture
def automatic_local(monkeypatch):
    """Keep synthetic mixed-mode libraries for tests of unrelated browse features."""
    monkeypatch.setattr('src.flowinone.catalog.modes.LOCAL_POLICY', None)

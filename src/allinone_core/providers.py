"""Optional, data-only provider settings shared by the app and worker."""
import json
from pathlib import Path


def load_profile(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Provider settings must be a JSON object")
    return data


PROFILE = load_profile(Path(__file__).resolve().parents[2] / ".flowinone_local" / "providers.json")

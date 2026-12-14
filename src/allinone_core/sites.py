"""Declarative download capabilities. Hosts alone never authorize downloads."""
from dataclasses import dataclass

from .providers import PROFILE


@dataclass(frozen=True)
class SourceSpec:
    site: str
    kind: str
    destination: str
    handler: str  # Compatibility entry point, also used by source boundary checks.
    height_policy: str = "fixed"  # fixed | select | ignore (legacy image CLI option)
    folder_policy: str = "choose"  # choose | collection

    def capabilities(self) -> dict:
        return {"destinations": ["eagle", "local"], "max_height": self.height_policy == "select",
                "folder_policy": self.folder_policy}


# Only actual media downloaders belong here. Bookmark classification is separate.
ROUTES = {key: SourceSpec(**value) for key, value in PROFILE.get("routes", {}).items()}
ROUTES.setdefault("video:youtube", SourceSpec(
    "YouTube", "video", "eagle", "download_youtube_to_EAGLE.py", height_policy="select",
))
_ADAPTER_ROUTES = {
    **dict.fromkeys(("youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "youtube-nocookie.com"), "video:youtube"),
    **PROFILE.get("adapters", {}),
}
_PUBLIC_ADAPTERS = PROFILE.get("public_adapters", {})
_EXACT_HOSTS = {"m.youtube.com", "music.youtube.com", *PROFILE.get("exact_hosts", ())}


def fixed_route(host):
    base = host.removeprefix('www.')
    if base in _EXACT_HOSTS and host != base:
        return None
    return _ADAPTER_ROUTES.get(base)


def public_adapter_name(host):
    return _PUBLIC_ADAPTERS.get(host.removeprefix('www.'))


def supported_sites() -> list[dict]:
    return [
        {"route": route, "site": spec.site, "kind": spec.kind, "destination": spec.destination,
         **spec.capabilities()}
        for route, spec in ROUTES.items()
    ]

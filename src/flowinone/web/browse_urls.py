"""Validate local browse destinations without loading UI rendering code."""

from urllib.parse import urlsplit


def safe_browse_return(value):
    if not value or len(value) > 4000 or "\\" in value:
        return None
    try:
        target = urlsplit(value)
    except ValueError:
        return None
    if target.scheme or target.netloc or not target.path.startswith("/"):
        return None
    allowed = ("/navigator/", "/faces/", "/home/", "/collections/", "/albums/", "/watch/", "/both/", "/chrome/", "/chrome_youtube/", "/EAGLE_", "/folders/", "/library/")
    return value if target.path in {"/", "/search", "/navigator"} or target.path.startswith(allowed) else None

"""Explicit URL policies for page identity, audited cleanup and signed downloads.

Keep policy differences intentional: library cleanup preserves query spelling;
page identity retains its historical encoding; media URLs retain their signature.
"""
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlsplit, urlunsplit

PAGE_TRACKING_KEYS = frozenset({"fbclid", "gclid", "mc_cid", "mc_eid", "ref_src", "spm"})
LIBRARY_TRACKING_KEYS = frozenset({
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ref", "ref_",
})


def _web_parts(value: str):
    try:
        parsed = urlsplit(value.strip())
        if parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
            parsed.port  # Validate ports before any caller constructs a netloc.
            return parsed
    except ValueError:
        pass
    return None


def _netloc(host: str, scheme: str, port: int | None) -> str:
    host = f"[{host}]" if ":" in host else host
    if port is None or (scheme, port) in {("http", 80), ("https", 443)}:
        return host
    return f"{host}:{port}"


def _tracking(key: str, keys: frozenset[str]) -> bool:
    lowered = key.casefold()
    return lowered.startswith("utm_") or lowered in keys


BOOKMARK_TRACKING_KEYS = frozenset({"fbclid", "gclid", "igshid", "si"})


def normalize_page_url(value: str, *, tracking_keys=PAGE_TRACKING_KEYS) -> str | None:
    parsed = _web_parts(str(value or ""))
    if parsed is None:
        return None
    host = parsed.hostname.casefold().rstrip(".")
    if not host:
        return None
    scheme = parsed.scheme.casefold()
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
             if not _tracking(key, tracking_keys)]
    return urlunsplit((scheme, _netloc(host, scheme, parsed.port or None),
                       parsed.path or "/", urlencode(query, doseq=True), ""))


def normalize_library_url(value: str) -> str | None:
    parsed = _web_parts(value)
    if parsed is None or parsed.username or parsed.password:
        return None
    scheme = parsed.scheme.lower()
    query = "&".join(part for part in parsed.query.split("&")
                     if not _tracking(unquote_plus(part.partition("=")[0]), LIBRARY_TRACKING_KEYS))
    return urlunsplit((scheme, _netloc(parsed.hostname.lower(), scheme, parsed.port),
                       parsed.path or "/", query, ""))


def normalize_media_url(value: str) -> str | None:
    parsed = _web_parts(value)
    if parsed is None:
        return None
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))


def _url_key(canonical: str | None, *, fold_case: bool = False) -> str | None:
    if canonical is None:
        return None
    parsed = urlsplit(canonical)
    key = urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/") or "/", parsed.query, ""))
    return key.casefold() if fold_case else key


def page_url_key(value: str) -> str | None:
    return _url_key(normalize_page_url(value))


def library_url_key(value: str) -> str | None:
    return _url_key(normalize_library_url(value), fold_case=True)


def matches_web_origin(parts, hosts, *, https_only=False):
    """Check a parsed URL against the source's hosts and allowed web ports."""
    schemes = {'https'} if https_only else {'http', 'https'}
    ports = {None, 443} if https_only else {None, 80, 443}
    return (parts.scheme in schemes and parts.hostname in hosts
            and not parts.username and not parts.password and parts.port in ports)

"""Website domains derived from the Catalog item's original URL."""

import re
from functools import lru_cache
from urllib.parse import urlsplit


_DNS_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
_WWW_PREFIX = re.compile(r'^(?:www\.)+')


@lru_cache(maxsize=512)
def normalize_site_domain(value: str) -> str:
    host = value.strip().removesuffix('.')
    if not host:
        return ''
    try:
        host = host.encode('idna').decode('ascii').lower()
    except UnicodeError:
        return ''
    host = _WWW_PREFIX.sub('', host)
    if len(host) <= 253 and all(_DNS_LABEL.fullmatch(label) for label in host.split('.')):
        return host
    return ''


def site_domain_filter(value: str) -> str:
    domain = normalize_site_domain(value)
    if value and not domain:
        raise ValueError('請輸入有效的原始網站網域。')
    return domain


def site_domain_from_url(value: str | None) -> str:
    if not value:
        return ''
    try:
        url = urlsplit(value)
        if url.scheme in {'http', 'https'} and url.hostname and url.port != 0:
            return normalize_site_domain(url.hostname)
    except ValueError:
        pass
    return ''


SITE_DOMAIN_SQL = 'flowinone_site_domain(i.original_url)'

# Attribute a folder album without an original URL only when all its active
# members point to the same website. An empty member domain breaks consensus.
def album_site_domains_sql(*, single=False):
    # Restrict the input before materialization for a detail request.
    restriction = 'AND membership.album_id=:album_id' if single else ''
    return f'''
    WITH member_domains AS MATERIALIZED (
        SELECT membership.album_id, flowinone_site_domain(member.original_url) AS domain
        FROM catalog_items i JOIN catalog_album_members membership ON membership.album_id=i.id
        JOIN catalog_items member ON member.id=membership.member_id AND member.is_deleted=0
        WHERE i.item_type='album' AND i.is_deleted=0 AND {SITE_DOMAIN_SQL}='' {restriction}
        AND EXISTS (SELECT 1 FROM catalog_origins album_origin
                    WHERE album_origin.catalog_item_id=i.id AND album_origin.source_kind='eagle'
                    AND album_origin.stale=0)
        AND EXISTS (SELECT 1 FROM catalog_origins member_origin
                    WHERE member_origin.catalog_item_id=member.id AND member_origin.source_kind='eagle'
                    AND member_origin.stale=0)
    )
    SELECT album_id, MIN(domain) AS domain FROM member_domains
    GROUP BY album_id HAVING MIN(domain)<>'' AND MIN(domain)=MAX(domain)
    '''


EAGLE_ALBUM_SITE_DOMAINS_SQL = album_site_domains_sql()

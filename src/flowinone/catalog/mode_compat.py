"""Boundary translations for links, external metadata and persistent identifiers."""

LEGACY_MODES = {'non-h': 'general', 'h': 'nsfw'}
HASH_MODES = {new: old for old, new in LEGACY_MODES.items()}


def collection_key(key, mapping=LEGACY_MODES):
    for before, after in mapping.items():
        if key == before + '-all':
            return after + '-all'
        prefix = 'auto-' + before + '-'
        if key.startswith(prefix):
            return 'auto-' + after + '-' + key[len(prefix):]
    return key


LEGACY_ATTRIBUTES = {'browse_mode=H': 'browse_mode=NSFW', 'browse_mode=non-H': 'browse_mode=General'}
HASH_ATTRIBUTES = {new: old for old, new in LEGACY_ATTRIBUTES.items()}


def signature_payload(payload):
    """Keep old pagination cursors, saved query signatures and feedback scopes valid."""
    for name in ('mode', 'channel'):
        if name in payload:
            payload[name] = HASH_MODES.get(payload[name], payload[name])
    if 'attribute' in payload:
        payload['attribute'] = [HASH_ATTRIBUTES.get(item, item) for item in payload['attribute']]
    target = payload.get('target', '')
    if target.startswith('collection:'):
        payload['target'] = 'collection:' + collection_key(target.partition(':')[2], HASH_MODES)
    return payload

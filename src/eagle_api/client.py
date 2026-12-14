"""Compatibility imports. Update the pinned allinone-core subtree, not this client."""
if __package__ == "eagle_api":
    from allinone_core.eagle import client as _client
else:
    from ..allinone_core.eagle import client as _client

EagleAPIError = _client.EagleAPIError
EagleClient = _client.EagleClient
EagleAdminClient = _client.EagleAdminClient
default_client = _client.default_client
DEFAULT_BASE_URL = _client.DEFAULT_BASE_URL
DEFAULT_TIMEOUT = _client.DEFAULT_TIMEOUT
MAX_PAGE_SIZE = _client.MAX_PAGE_SIZE
DEFAULT_MAX_PAGES = _client.DEFAULT_MAX_PAGES
EagleCapabilities = _client.EagleCapabilities
EaglePage = _client.EaglePage

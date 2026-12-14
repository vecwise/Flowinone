"""Eagle Web API v2 public interface."""
from .client import EagleAdminClient, EagleAPIError, EagleClient, default_client
from .models import EagleAIResult, EagleCapabilities, EaglePage
from .responses import library_path, response_rows

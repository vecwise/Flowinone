"""Compatibility imports for the shared Eagle value objects."""
if __package__ == "eagle_api":
    from allinone_core.eagle.models import EagleAIResult, EagleCapabilities, EaglePage
else:
    from ..allinone_core.eagle.models import EagleAIResult, EagleCapabilities, EaglePage

"""Navigator destinations with a fixed browse mode or media type."""
from typing import Literal
from .media import MEDIA_LABELS

BrowseChannel = Literal['', 'general', 'music', 'video', 'album']
MODE_CHANNELS = {'general': 'General', 'music': 'Music'}
MEDIA_CHANNELS = ('video', 'album')
CHANNEL_LABELS = {**MODE_CHANNELS, **{media: MEDIA_LABELS[media] for media in MEDIA_CHANNELS}}

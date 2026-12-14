"""Navigator destinations with a fixed browse mode or media type."""
from typing import Literal
from .media import MEDIA_LABELS

BrowseChannel = Literal['', 'non-h', 'music', 'video', 'album']
MODE_CHANNELS = {'non-h': 'non-H', 'music': 'Music'}
MEDIA_CHANNELS = ('video', 'album')
CHANNEL_LABELS = {**MODE_CHANNELS, **{media: MEDIA_LABELS[media] for media in MEDIA_CHANNELS}}

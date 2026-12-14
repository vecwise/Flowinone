"""One registry for fixed-media Navigator channels and their shared UI copy."""
from typing import Literal
from .media import MEDIA_LABELS

BrowseChannel = Literal['', 'video', 'album']
CHANNEL_LABELS = {media: MEDIA_LABELS[media] for media in ('video', 'album')}

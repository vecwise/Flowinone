"""Catalog adapter. The preview app retains the unassigned faces as well."""
from src.allinone_core.vision.buffalo import (
    BUFFALO_FILES, DETECTION_SCORE, MAX_DISTANCE, MIN_FACES,
    BuffaloFaceModels, Face, buffalo_model_files, verify_digest,
)
from src.allinone_core.vision.clustering import cluster_faces as _cluster_faces


def cluster_faces(faces):
    groups, _ = _cluster_faces(faces)
    return groups

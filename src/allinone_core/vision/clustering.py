"""Density clustering with one vote per photograph and explicit review candidates."""
from collections import deque
from operator import attrgetter

from .buffalo import MAX_DISTANCE, MIN_FACES


def cluster_faces(faces, max_distance=MAX_DISTANCE, min_faces=MIN_FACES, *, photo_id=attrgetter("photo_id")):
    """Cluster dense cores, then assign border faces to the nearest available core."""
    import numpy as np
    from scipy.spatial import cKDTree

    if not 0 <= max_distance <= 2 or min_faces < 1:
        raise ValueError("Invalid face clustering thresholds")
    eligible, uncertain = [], []
    for face in faces:
        vector = face.embedding
        if vector is None or not np.isfinite(vector).all() or not np.linalg.norm(vector):
            uncertain.append(face)
        else:
            eligible.append(face)
    if len(eligible) < min_faces:
        return [], eligible + uncertain

    vectors = np.stack([face.embedding for face in eligible]).astype(np.float64)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    photo_ids = [photo_id(face) for face in eligible]
    tree = cKDTree(vectors)
    # On unit vectors the squared Euclidean distance is twice the cosine distance.
    radius = np.nextafter(np.sqrt(2 * max_distance), np.inf)

    def neighbors(index):
        return tree.query_ball_point(vectors[index], radius)

    def distance(origin, other):
        delta = vectors[origin] - vectors[other]
        return float(delta @ delta)

    core = [len({photo_ids[j] for j in neighbors(i)}) >= min_faces for i in range(len(eligible))]
    assignments = [-1] * len(eligible)
    members = []
    used_photos = []

    def assign(index, label):
        assignments[index] = label
        members[label].append(index)
        used_photos[label].add(photo_ids[index])

    for seed, is_core in enumerate(core):
        if not is_core or assignments[seed] != -1:
            continue
        label = len(members)
        members.append([])
        used_photos.append(set())
        assign(seed, label)
        pending = deque([seed])
        while pending:
            current = pending.popleft()
            candidates = [j for j in neighbors(current) if core[j] and assignments[j] == -1]
            for candidate in sorted(candidates, key=lambda j: (distance(current, j), j)):
                if photo_ids[candidate] not in used_photos[label]:
                    assign(candidate, label)
                    pending.append(candidate)

    # Border faces attach to one group and never bridge two core groups.
    for index, label in enumerate(assignments):
        if label != -1:
            continue
        candidates = [j for j in neighbors(index) if core[j] and photo_ids[index] not in used_photos[assignments[j]]]
        if candidates:
            closest = min(candidates, key=lambda j: (distance(index, j), j))
            assign(index, assignments[closest])

    kept = {label for label, group in enumerate(members) if len(group) >= min_faces}
    groups = [[eligible[i] for i in group] for label, group in enumerate(members) if label in kept]
    uncertain.extend(face for face, label in zip(eligible, assignments) if label not in kept)
    return sorted(groups, key=len, reverse=True), uncertain
